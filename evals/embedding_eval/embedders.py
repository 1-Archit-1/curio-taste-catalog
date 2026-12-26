"""Embedders compared in the #20 eval: three local ONNX models and the Gemini reference.

Local models run on `onnxruntime` + `tokenizers` only (no torch), which is what production
would need. Every embedder returns float32, L2-normalized `(n, dims)` arrays.

Model facts, checked against the model cards and the ONNX exports (see README of each repo):

- `granite-r2` / `granite-small-r2`: CLS pooling, no query/document prefixes
  (ibm-granite/granite-embedding-{,small-}english-r2: `1_Pooling/config.json`
  `pooling_mode_cls_token: true`). The ONNX exports expose a `sentence_embedding` output, which
  `_check_pooling` verifies equals `last_hidden_state[:, 0]` here. Native context is 8192; inputs
  are capped at `MAX_TOKENS`.
- `embeddinggemma-300m`: the ONNX `sentence_embedding` output already has mean pooling and the
  two dense layers applied. Queries use `task: search result | query: `, documents use
  `title: none | text: ` (google/embeddinggemma-300m card, "Prompt Instructions").
- `gemini-embedding-001`: `batchEmbedContents` with `outputDimensionality=768`; the API does
  not normalize below the native size, so we do.

Run `python -m evals.embedding_eval.embedders --sanity` to check each model.
"""

import argparse
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import httpx
import numpy as np

from evals.embedding_eval.env import load_key

MODEL_NAMES = ("granite-r2", "granite-small-r2", "embeddinggemma-300m", "gemini-embedding-001")

MAX_TOKENS = 512
BATCH_SIZE = 32
GEMINI_BATCH_SIZE = 100
GEMINI_DIMS = 768
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_MAX_TRIES = 6
GEMINI_MAX_WAIT_SECONDS = 60.0

MODELS_DIR = Path(__file__).resolve().parent / "cache" / "models"


class _Spec:
    def __init__(
        self, repo: str, dims: int, query_prefix: str = "", document_prefix: str = ""
    ) -> None:
        self.repo = repo
        self.dims = dims
        self.query_prefix = query_prefix
        self.document_prefix = document_prefix


_LOCAL: dict[str, _Spec] = {
    "granite-r2": _Spec("onnx-community/granite-embedding-english-r2-ONNX", 768),
    "granite-small-r2": _Spec("onnx-community/granite-embedding-small-english-r2-ONNX", 384),
    "embeddinggemma-300m": _Spec(
        "onnx-community/embeddinggemma-300m-ONNX",
        768,
        query_prefix="task: search result | query: ",
        document_prefix="title: none | text: ",
    ),
}
_TOKENIZER_FILES = ["tokenizer.json", "tokenizer_config.json", "special_tokens_map.json"]


class Embedder(Protocol):
    name: str
    dims: int

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray: ...

    def embed_queries(self, texts: Sequence[str]) -> np.ndarray: ...


def l2_normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if np.any(norms == 0):
        raise ValueError("embedding has zero norm")
    return (vectors / norms).astype(np.float32)


class OnnxEmbedder:
    """A local ONNX sentence-embedding model. `quantized` loads `model_quantized.onnx`."""

    def __init__(self, name: str, *, threads: int | None = None, quantized: bool = False) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer, Truncation

        spec = _LOCAL[name]
        self.name = name
        self.dims = spec.dims
        self.quantized = quantized
        self._query_prefix = spec.query_prefix
        self._document_prefix = spec.document_prefix

        onnx_stem = "model_quantized" if quantized else "model"
        model_dir = _download(name, onnx_stem)
        graph = model_dir / "onnx" / f"{onnx_stem}.onnx"
        # Files actually loaded: the graph, its external weights, and the tokenizer.
        self.model_files = [
            graph,
            model_dir / "onnx" / f"{onnx_stem}.onnx_data",
            *(model_dir / f for f in _TOKENIZER_FILES),
        ]

        start = time.perf_counter()
        options = ort.SessionOptions()
        options.log_severity_level = 3
        if threads is not None:
            options.intra_op_num_threads = threads
            options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(graph), sess_options=options, providers=["CPUExecutionProvider"]
        )
        tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        tokenizer.truncation = Truncation(max_length=MAX_TOKENS)
        self._tokenizer = tokenizer.compile()
        pad_token = json.loads((model_dir / "tokenizer_config.json").read_text())["pad_token"]
        if isinstance(pad_token, dict):
            pad_token = pad_token["content"]
        pad_id = self._tokenizer.token_to_id(pad_token)
        if pad_id is None:
            raise RuntimeError(f"{name}: pad token {pad_token!r} not in vocabulary")
        self._pad_id = pad_id
        self._input_names = {i.name for i in self._session.get_inputs()}
        self.load_seconds = time.perf_counter() - start

    @property
    def size_bytes(self) -> int:
        return sum(f.stat().st_size for f in self.model_files if f.exists())

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        return self._embed([self._document_prefix + t for t in texts])

    def embed_queries(self, texts: Sequence[str]) -> np.ndarray:
        return self._embed([self._query_prefix + t for t in texts])

    def _embed(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dims), dtype=np.float32)
        # Sort by length so each batch pads as little as possible; restore order afterwards.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        out = np.empty((len(texts), self.dims), dtype=np.float32)
        for start in range(0, len(order), BATCH_SIZE):
            idx = order[start : start + BATCH_SIZE]
            out[idx] = self._run_batch([texts[i] for i in idx])
        return l2_normalize(out)

    def _run_batch(self, texts: list[str]) -> np.ndarray:
        encodings = self._tokenizer.encode_batch(texts)
        width = max(len(e.ids) for e in encodings)
        input_ids = np.full((len(texts), width), self._pad_id, dtype=np.int64)
        attention_mask = np.zeros((len(texts), width), dtype=np.int64)
        for row, enc in enumerate(encodings):
            input_ids[row, : len(enc.ids)] = enc.ids
            attention_mask[row, : len(enc.ids)] = 1
        feeds = {"input_ids": input_ids, "attention_mask": attention_mask}
        feeds = {k: v for k, v in feeds.items() if k in self._input_names}
        (embedding,) = self._session.run(["sentence_embedding"], feeds)
        return np.asarray(embedding, dtype=np.float32)

    def _check_pooling(self, text: str = "a heist crew plans one last job") -> float:
        """Max abs difference between `sentence_embedding` and the CLS token (granite only)."""
        enc = self._tokenizer.encode_batch([text])[0]
        feeds = {
            "input_ids": np.array([enc.ids], dtype=np.int64),
            "attention_mask": np.ones((1, len(enc.ids)), dtype=np.int64),
        }
        hidden, sentence = self._session.run(["last_hidden_state", "sentence_embedding"], feeds)
        return float(np.abs(hidden[0, 0] - sentence[0]).max())


def _download(name: str, onnx_stem: str) -> Path:
    from huggingface_hub import snapshot_download

    target = MODELS_DIR / name
    patterns = [*_TOKENIZER_FILES, f"onnx/{onnx_stem}.onnx", f"onnx/{onnx_stem}.onnx_data"]
    snapshot_download(_LOCAL[name].repo, local_dir=target, allow_patterns=patterns)
    return target


class GeminiRestEmbedder:
    """Gemini via `batchEmbedContents`, 768-d, L2-normalized. The key never leaves the header."""

    name = "gemini-embedding-001"
    dims = GEMINI_DIMS

    def __init__(self, api_key: str | None = None) -> None:
        self._headers = {"x-goog-api-key": (api_key or load_key("GEMINI_API_KEY")).strip()}
        self._http = httpx.Client(timeout=60.0)

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        return self._embed(texts, "RETRIEVAL_DOCUMENT")

    def embed_queries(self, texts: Sequence[str]) -> np.ndarray:
        return self._embed(texts, "RETRIEVAL_QUERY")

    def _embed(self, texts: Sequence[str], task_type: str) -> np.ndarray:
        rows: list[list[float]] = []
        for start in range(0, len(texts), GEMINI_BATCH_SIZE):
            rows.extend(self._batch(texts[start : start + GEMINI_BATCH_SIZE], task_type))
        if not rows:
            return np.zeros((0, self.dims), dtype=np.float32)
        return l2_normalize(np.asarray(rows, dtype=np.float32))

    def _batch(self, texts: Sequence[str], task_type: str) -> list[list[float]]:
        model = f"models/{self.name}"
        body = {
            "requests": [
                {
                    "model": model,
                    "content": {"parts": [{"text": t}]},
                    "taskType": task_type,
                    "outputDimensionality": GEMINI_DIMS,
                }
                for t in texts
            ]
        }
        url = f"{GEMINI_BASE_URL}/{model}:batchEmbedContents"
        for attempt in range(GEMINI_MAX_TRIES):
            try:
                resp = self._http.post(url, json=body, headers=self._headers)
            except httpx.HTTPError as exc:
                if attempt == GEMINI_MAX_TRIES - 1:
                    raise RuntimeError(f"Gemini request failed: {type(exc).__name__}") from None
                time.sleep(_backoff(attempt, None))
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt == GEMINI_MAX_TRIES - 1:
                    raise RuntimeError(f"Gemini returned HTTP {resp.status_code}")
                time.sleep(_backoff(attempt, resp.headers.get("Retry-After")))
                continue
            if resp.status_code != 200:
                raise RuntimeError(f"Gemini returned HTTP {resp.status_code}")
            vectors = [e["values"] for e in resp.json()["embeddings"]]
            if len(vectors) != len(texts) or any(len(v) != GEMINI_DIMS for v in vectors):
                raise RuntimeError("Gemini returned an unexpected number or size of embeddings")
            return vectors
        raise AssertionError("unreachable")


def _backoff(attempt: int, retry_after: str | None) -> float:
    try:
        delay = float(retry_after) if retry_after is not None else float(2**attempt)
    except ValueError:
        delay = float(2**attempt)
    return min(max(delay, 0.0), GEMINI_MAX_WAIT_SECONDS)


def get_embedder(name: str, *, threads: int | None = None, quantized: bool = False) -> Embedder:
    if name == "gemini-embedding-001":
        return GeminiRestEmbedder()
    if name in _LOCAL:
        return OnnxEmbedder(name, threads=threads, quantized=quantized)
    raise ValueError(f"unknown model {name!r}; expected one of {MODEL_NAMES}")


# --- sanity check -----------------------------------------------------------------------

_HEIST_A = (
    "A crew of expert thieves plans an elaborate robbery of a heavily guarded casino vault, "
    "but double-crosses and a relentless detective threaten to unravel the perfect score."
)
_HEIST_B = (
    "A charismatic mastermind assembles a team of specialists to break into a high-security "
    "bank and steal a fortune, racing the police and betrayal inside the group."
)
_KIDS_MUSICAL = (
    "A cheerful animated musical for children about a singing talking snowman and a young "
    "princess who learn about friendship, with lots of catchy songs and silly sidekicks."
)
_XMAS_COMEDY = (
    "A warm, funny holiday comedy about a family whose chaotic Christmas Eve gathering goes "
    "hilariously wrong, with festive decorations, snowy lights and a heartfelt ending."
)
_WAR_DRAMA = (
    "A grim and harrowing war drama following a platoon of soldiers on the frontline during a "
    "brutal winter offensive, facing loss, fear and moral compromise."
)
_QUERY = "cozy christmas comedy"


def sanity(models: Sequence[str] = MODEL_NAMES, *, include_quantized: bool = True) -> bool:
    """Print cosines for each model and return True if every model passes."""
    ok = True
    for name in models:
        variants = [False]
        if include_quantized and name in _LOCAL:
            variants.append(True)
        for quantized in variants:
            label = f"{name}{' (quantized)' if quantized else ''}"
            embedder = get_embedder(name, quantized=quantized)
            docs = embedder.embed_documents([_HEIST_A, _HEIST_B, _KIDS_MUSICAL, _XMAS_COMEDY])
            docs2 = embedder.embed_documents([_WAR_DRAMA])
            query = embedder.embed_queries([_QUERY])[0]
            paraphrase = float(docs[0] @ docs[1])
            unrelated = float(docs[0] @ docs[2])
            q_xmas = float(query @ docs[3])
            q_war = float(query @ docs2[0])
            norm_ok = bool(np.allclose(np.linalg.norm(docs, axis=1), 1.0, atol=1e-4))
            passed = paraphrase > unrelated and q_xmas > q_war and norm_ok
            ok = ok and passed
            print(
                f"{label:36s} {'PASS' if passed else 'FAIL'}  "
                f"paraphrase={paraphrase:.3f} unrelated={unrelated:.3f}  "
                f"query~xmas={q_xmas:.3f} query~war={q_war:.3f}  dims={docs.shape[1]} "
                f"normalized={norm_ok}"
            )
            if isinstance(embedder, OnnxEmbedder) and name.startswith("granite") and not quantized:
                diff = embedder._check_pooling()
                print(f"  granite sentence_embedding vs CLS token max abs diff: {diff:.2e}")
                ok = ok and diff < 1e-4
    return ok


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sanity", action="store_true", help="run the pooling/prompt checks")
    parser.add_argument("--models", nargs="+", choices=MODEL_NAMES, default=list(MODEL_NAMES))
    parser.add_argument("--no-quantized", action="store_true", help="skip quantized variants")
    args = parser.parse_args(argv)
    if not args.sanity:
        parser.print_help()
        return 2
    return 0 if sanity(args.models, include_quantized=not args.no_quantized) else 1


if __name__ == "__main__":
    sys.exit(main())
