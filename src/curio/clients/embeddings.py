"""Local title and query embeddings on ONNX Runtime (ADR 0011).

Ported from `evals/embedding_eval/embedders.py::OnnxEmbedder`, where pooling, prompts and
truncation were checked. The ONNX export's `sentence_embedding` output already applies the
model's mean pooling and dense layers, so the only post-processing here is L2 normalization.

Model files are not in the image. The first process that embeds downloads them from a pinned
Hugging Face revision into `cache_dir`, verifies each one against a pinned sha256, and holds an
exclusive file lock while doing so, so concurrent workers sharing the cache volume download once.
A model is loaded lazily on the first embed call and kept for the life of the process (about
1.3 GB for `embeddinggemma-300m`). Inference is CPU-bound and runs in a thread, off the event loop.

This is the one client that runs a model in-process, so it uses `onnxruntime`, `tokenizers` and
`numpy` as well as `httpx` (see the layer table in `docs/architecture.md`). The heavy imports
happen at load time, so importing this module for `MODELS` stays cheap.
"""

import asyncio
import fcntl
import hashlib
import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx
import numpy as np

EMBEDDING_DIMENSIONS = 768
MAX_TOKENS = 512
BATCH_SIZE = 32
HF_BASE_URL = "https://huggingface.co"
DOWNLOAD_CHUNK_BYTES = 1 << 20
DOWNLOAD_TIMEOUT = httpx.Timeout(30.0)

log = logging.getLogger(__name__)


class EmbeddingError(Exception):
    """The model could not be downloaded, verified or run. Messages are safe to show users."""


@dataclass(frozen=True)
class ModelFile:
    path: str  # relative to the repo root
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelSpec:
    """A pinned ONNX embedding model. `model_id` is the `EMBEDDING_MODEL` setting value.

    A new `revision` whose weights differ must get a new `model_id`, because the stored
    embedding version is built from `model_id` and that is what triggers a re-embed.
    """

    model_id: str
    repo: str
    revision: str
    graph: str  # the ONNX graph among `files`
    files: tuple[ModelFile, ...]
    dims: int
    query_prefix: str
    document_prefix: str


# Hashes: `lfs.oid` from the Hub tree API at `revision` for LFS files; tokenizer_config.json is
# not in LFS, so its sha256 was computed from the file downloaded at `revision`.
MODELS: dict[str, ModelSpec] = {
    "embeddinggemma-300m": ModelSpec(
        model_id="embeddinggemma-300m",
        repo="onnx-community/embeddinggemma-300m-ONNX",
        revision="5090578d9565bb06545b4552f76e6bc2c93e4a66",
        graph="onnx/model.onnx",
        files=(
            ModelFile(
                "onnx/model.onnx",
                479_932,
                "ea91fd315a7c152d427d231746f0f811a1ac93beaba656abfdf2b24e091265e4",
            ),
            ModelFile(
                "onnx/model.onnx_data",
                1_234_521_088,
                "ef835ae565d8695236652475903078e8ed794c7c35faf1164d78ec3238e8a88d",
            ),
            ModelFile(
                "tokenizer.json",
                20_323_312,
                "4dda02faaf32bc91031dc8c88457ac272b00c1016cc679757d1c441b248b9c47",
            ),
            ModelFile(
                "tokenizer_config.json",
                1_156_830,
                "3ca953eea6c3c9fcda9cf3df22949ff18b216f7c74bd6459230f3f1013953f3a",
            ),
        ),
        dims=EMBEDDING_DIMENSIONS,
        # google/embeddinggemma-300m model card, "Prompt Instructions".
        query_prefix="task: search result | query: ",
        document_prefix="title: none | text: ",
    ),
}


# --- model files -----------------------------------------------------------------------------


def ensure_model_files(spec: ModelSpec, cache_dir: Path) -> Path:
    """Return the directory holding `spec`'s verified files, downloading any that are missing.

    The check and the download both happen under an exclusive `flock`, so a worker that waited
    for another one's download finds valid files and doesn't download again.
    """
    target = Path(cache_dir) / spec.model_id / spec.revision
    target.mkdir(parents=True, exist_ok=True)
    with open(target / ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # released when the file is closed
        for leftover in target.rglob("*.partial"):  # from a process killed mid-download
            leftover.unlink(missing_ok=True)
        missing = [f for f in spec.files if not _is_valid(target / f.path, f)]
        if missing:
            # Hugging Face `resolve` URLs redirect to a CDN on another host, so redirects are
            # followed here on purpose. (The Letterboxd client restricts redirects deliberately;
            # this is a pinned, hash-checked download, so the redirect target can't change what
            # gets loaded.)
            with httpx.Client(follow_redirects=True, timeout=DOWNLOAD_TIMEOUT) as http:
                for file in missing:
                    log.info("Downloading %s/%s@%s", spec.repo, file.path, spec.revision[:8])
                    _download(http, spec, file, target / file.path)
    return target


def _is_valid(path: Path, file: ModelFile) -> bool:
    if not path.is_file() or path.stat().st_size != file.size:
        return False
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(DOWNLOAD_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest() == file.sha256


def _download(http: httpx.Client, spec: ModelSpec, file: ModelFile, dest: Path) -> None:
    """Stream `file` to a temp file next to `dest`, hashing as it goes, then move it into place."""
    url = f"{HF_BASE_URL}/{spec.repo}/resolve/{spec.revision}/{file.path}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".partial")
    tmp = Path(tmp_name)
    try:
        digest = hashlib.sha256()
        size = 0
        with os.fdopen(fd, "wb") as out:
            try:
                with http.stream("GET", url) as resp:
                    if resp.status_code != 200:
                        raise EmbeddingError(
                            f"Embedding model download failed: HTTP {resp.status_code} "
                            f"for {file.path}"
                        )
                    for chunk in resp.iter_bytes(DOWNLOAD_CHUNK_BYTES):
                        out.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
            except httpx.HTTPError as exc:
                raise EmbeddingError(
                    f"Embedding model download failed: {type(exc).__name__} for {file.path}"
                ) from None
            out.flush()
            os.fsync(out.fileno())
        if size != file.size or digest.hexdigest() != file.sha256:
            raise EmbeddingError(f"Embedding model file {file.path} failed its checksum")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


# --- inference -------------------------------------------------------------------------------


class _Encoding(Protocol):
    ids: list[int]


class Tokenizer(Protocol):
    def encode_batch(self, texts: list[str]) -> Sequence[_Encoding]: ...


class InferenceSession(Protocol):
    def get_inputs(self) -> Sequence[Any]: ...
    def run(self, output_names: list[str], feeds: dict[str, np.ndarray]) -> Sequence[Any]: ...


def l2_normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if np.any(norms == 0):
        raise EmbeddingError("Embedding model returned a zero vector")
    return (vectors / norms).astype(np.float32)


def truncating(tokenizer: Any, max_tokens: int = MAX_TOKENS) -> Tokenizer:
    """Cap a `tokenizers.Tokenizer` at `max_tokens` and compile it for encoding."""
    from tokenizers import Truncation

    tokenizer.truncation = Truncation(max_length=max_tokens)
    return tokenizer.compile()


class OnnxModel:
    """A loaded ONNX sentence-embedding model. Synchronous; call it from a thread."""

    def __init__(
        self, session: InferenceSession, tokenizer: Tokenizer, *, pad_id: int, dims: int
    ) -> None:
        self._session = session
        self._tokenizer = tokenizer
        self._pad_id = pad_id
        self.dims = dims
        self._input_names = {i.name for i in session.get_inputs()}

    @classmethod
    def load(cls, spec: ModelSpec, model_dir: Path, *, threads: int) -> "OnnxModel":
        import onnxruntime as ort
        from tokenizers import Tokenizer as HfTokenizer

        options = ort.SessionOptions()
        options.log_severity_level = 3
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        session = ort.InferenceSession(
            str(model_dir / spec.graph), sess_options=options, providers=["CPUExecutionProvider"]
        )
        tokenizer = truncating(HfTokenizer.from_file(str(model_dir / "tokenizer.json")))
        pad_token = json.loads((model_dir / "tokenizer_config.json").read_text())["pad_token"]
        if isinstance(pad_token, dict):
            pad_token = pad_token["content"]
        pad_id = tokenizer.token_to_id(pad_token)  # type: ignore[attr-defined]
        if pad_id is None:
            raise EmbeddingError(f"{spec.model_id}: pad token {pad_token!r} not in vocabulary")
        return cls(session, tokenizer, pad_id=pad_id, dims=spec.dims)

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        """One L2-normalized float32 row per text, in input order."""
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
        embedding = np.asarray(embedding, dtype=np.float32)
        if embedding.shape != (len(texts), self.dims):
            raise EmbeddingError(f"Embedding model returned shape {embedding.shape}")
        return embedding


class LocalEmbedder:
    """Async embedder over a lazily loaded `OnnxModel`. Needs no API key.

    The model is loaded (and if necessary downloaded) on the first embed call, in the worker
    thread, behind a lock so concurrent first calls load it once.
    """

    def __init__(
        self,
        spec: ModelSpec,
        *,
        cache_dir: Path,
        threads: int,
        loader: Callable[[], OnnxModel] | None = None,
    ) -> None:
        self.model_id = spec.model_id
        self.dims = spec.dims
        self._query_prefix = spec.query_prefix
        self._document_prefix = spec.document_prefix
        self._loader = loader or (
            lambda: OnnxModel.load(spec, ensure_model_files(spec, cache_dir), threads=threads)
        )
        self._model: OnnxModel | None = None
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return self._model is not None

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed titles (`title: none | text: ...`)."""
        return await self._embed([self._document_prefix + t for t in texts])

    async def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed prompt and mood text (`task: search result | query: ...`)."""
        return await self._embed([self._query_prefix + t for t in texts])

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return (await asyncio.to_thread(self._embed_sync, texts)).tolist()

    def _embed_sync(self, texts: list[str]) -> np.ndarray:
        return self._get_model().embed(texts)

    def _get_model(self) -> OnnxModel:
        if self._model is None:
            with self._lock:
                if self._model is None:
                    self._model = self._loader()
        return self._model
