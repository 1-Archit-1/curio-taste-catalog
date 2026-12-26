import asyncio
import hashlib
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import WhitespaceSplit

from curio.clients.embeddings import (
    BATCH_SIZE,
    EMBEDDING_DIMENSIONS,
    HF_BASE_URL,
    MAX_TOKENS,
    MODELS,
    EmbeddingError,
    LocalEmbedder,
    ModelFile,
    ModelSpec,
    OnnxModel,
    ensure_model_files,
    truncating,
)

GEMMA = MODELS["embeddinggemma-300m"]


class FakeSession:
    """Stands in for an ONNX `InferenceSession`: a deterministic, unnormalized vector per row."""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.batches: list[np.ndarray] = []

    def get_inputs(self):
        return [SimpleNamespace(name="input_ids"), SimpleNamespace(name="attention_mask")]

    def run(self, output_names, feeds):
        assert output_names == ["sentence_embedding"]
        if self.delay:
            time.sleep(self.delay)  # CPU-bound work holds the thread, as real inference does
        ids = feeds["input_ids"]
        self.batches.append(ids)
        lengths = feeds["attention_mask"].sum(axis=1, keepdims=True).astype(np.float32)
        base = np.arange(1, EMBEDDING_DIMENSIONS + 1, dtype=np.float32)
        return [lengths * 3.0 + base]  # norm far from 1, so normalization is visible


class RecordingTokenizer:
    """One token per character, so the encoded length is the text length."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def encode_batch(self, texts):
        self.texts.extend(texts)
        return [SimpleNamespace(ids=[ord(c) % 100 + 1 for c in t]) for t in texts]


def fake_embedder(session=None, tokenizer=None, loader_calls=None) -> LocalEmbedder:
    session = session or FakeSession()
    tokenizer = tokenizer or RecordingTokenizer()

    def loader() -> OnnxModel:
        if loader_calls is not None:
            loader_calls.append(1)
            time.sleep(0.05)
        return OnnxModel(session, tokenizer, pad_id=0, dims=EMBEDDING_DIMENSIONS)

    return LocalEmbedder(GEMMA, cache_dir="/unused", threads=1, loader=loader)


async def test_documents_and_queries_get_their_prompt_prefixes():
    tokenizer = RecordingTokenizer()
    embedder = fake_embedder(tokenizer=tokenizer)
    await embedder.embed_documents(["a heist"])
    await embedder.embed_queries(["cozy christmas comedy"])
    assert tokenizer.texts == [
        "title: none | text: a heist",
        "task: search result | query: cozy christmas comedy",
    ]


async def test_vectors_are_768d_l2_normalized_lists_in_input_order():
    embedder = fake_embedder()
    texts = ["bbbbbbbbbb", "a", "cccccc"]
    vectors = await embedder.embed_documents(texts)
    assert isinstance(vectors, list) and all(isinstance(v, list) for v in vectors)
    assert all(isinstance(x, float) for x in vectors[0])
    assert [len(v) for v in vectors] == [EMBEDDING_DIMENSIONS] * 3
    assert np.allclose(np.linalg.norm(np.array(vectors), axis=1), 1.0, atol=1e-6)
    # Rows come back in input order even though batches are sorted by length.
    one = [await embedder.embed_documents([t]) for t in texts]
    assert np.allclose(np.array(vectors), np.array([o[0] for o in one]), atol=1e-6)


async def test_empty_input_does_not_load_the_model():
    calls: list[int] = []
    embedder = fake_embedder(loader_calls=calls)
    assert await embedder.embed_documents([]) == []
    assert calls == [] and not embedder.loaded


async def test_inputs_run_in_padded_batches_of_32():
    session = FakeSession()
    embedder = fake_embedder(session=session)
    await embedder.embed_documents(["x" * (i % 7 + 1) for i in range(BATCH_SIZE * 2 + 5)])
    assert [b.shape[0] for b in session.batches] == [BATCH_SIZE, BATCH_SIZE, 5]


def test_inputs_are_truncated_to_512_tokens():
    vocab = {"<pad>": 0, "[UNK]": 1, "word": 2}
    tokenizer = Tokenizer(WordLevel(vocab, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = WhitespaceSplit()
    session = FakeSession()
    model = OnnxModel(session, truncating(tokenizer), pad_id=0, dims=EMBEDDING_DIMENSIONS)
    model.embed(["word " * (MAX_TOKENS + 100), "word word"])
    (batch,) = session.batches
    assert batch.shape == (2, MAX_TOKENS)
    short, long = batch  # sorted by length
    assert (long == 2).all() and list(short[:3]) == [2, 2, 0]


async def test_model_loads_lazily_and_once_under_concurrent_first_calls():
    calls: list[int] = []
    embedder = fake_embedder(loader_calls=calls)
    assert calls == []
    await asyncio.gather(*(embedder.embed_documents(["t"]) for _ in range(4)))
    assert calls == [1]


async def test_inference_runs_off_the_event_loop():
    # 6 batches of 50 ms each. If inference blocked the loop, the ticker (standing in for the
    # lease heartbeat) couldn't run until it finished.
    embedder = fake_embedder(session=FakeSession(delay=0.05))
    ticks = 0
    done = asyncio.Event()

    async def ticker():
        nonlocal ticks
        while not done.is_set():
            ticks += 1
            await asyncio.sleep(0.01)

    task = asyncio.create_task(ticker())
    await embedder.embed_documents(["t"] * (BATCH_SIZE * 6))
    done.set()
    await task
    assert ticks >= 10


def test_embedding_model_registry_pins_revision_and_hashes():
    assert set(MODELS) == {"embeddinggemma-300m"}
    assert len(GEMMA.revision) == 40
    assert {f.path for f in GEMMA.files} == {
        "onnx/model.onnx",
        "onnx/model.onnx_data",
        "tokenizer.json",
        "tokenizer_config.json",
    }
    assert all(len(f.sha256) == 64 for f in GEMMA.files)
    assert GEMMA.graph in {f.path for f in GEMMA.files}
    assert GEMMA.dims == EMBEDDING_DIMENSIONS


# --- model download -------------------------------------------------------------------------

CONTENT = {"onnx/model.onnx": b"graph-bytes", "tokenizer.json": b'{"tokenizer": 1}'}


def small_spec(**content: bytes) -> ModelSpec:
    files = tuple(
        ModelFile(path, len(data), hashlib.sha256(data).hexdigest())
        for path, data in (content or CONTENT).items()
    )
    return replace(GEMMA, revision="a" * 40, files=files)


def url(spec: ModelSpec, path: str) -> str:
    return f"{HF_BASE_URL}/{spec.repo}/resolve/{spec.revision}/{path}"


def mock_files(respx_mock, spec, content=CONTENT, delay=0.0):
    routes = {}
    for path, data in content.items():

        def reply(request, data=data):
            time.sleep(delay)
            return httpx.Response(200, content=data)

        routes[path] = respx_mock.get(url(spec, path)).mock(side_effect=reply)
    return routes


def test_download_fetches_the_pinned_revision_and_verifies_it(tmp_path, respx_mock):
    spec = small_spec()
    routes = mock_files(respx_mock, spec)
    model_dir = ensure_model_files(spec, tmp_path)
    assert model_dir == tmp_path / spec.model_id / spec.revision
    for path, data in CONTENT.items():
        assert (model_dir / path).read_bytes() == data
        assert routes[path].call_count == 1
    assert not list(model_dir.rglob("*.partial"))
    # Already present and valid: nothing is downloaded again.
    ensure_model_files(spec, tmp_path)
    assert all(r.call_count == 1 for r in routes.values())


def test_download_follows_the_cdn_redirect(tmp_path, respx_mock):
    spec = small_spec(**{"tokenizer.json": b"tok"})
    cdn = "https://cdn-lfs.hf.example/blob/tok"
    respx_mock.get(url(spec, "tokenizer.json")).mock(
        return_value=httpx.Response(302, headers={"Location": cdn})
    )
    respx_mock.get(cdn).mock(return_value=httpx.Response(200, content=b"tok"))
    model_dir = ensure_model_files(spec, tmp_path)
    assert (model_dir / "tokenizer.json").read_bytes() == b"tok"


def test_a_file_with_the_wrong_hash_is_rejected_and_not_kept(tmp_path, respx_mock):
    spec = small_spec(**{"tokenizer.json": b"expected"})
    respx_mock.get(url(spec, "tokenizer.json")).mock(
        return_value=httpx.Response(200, content=b"tampered")
    )
    with pytest.raises(EmbeddingError, match="checksum"):
        ensure_model_files(spec, tmp_path)
    model_dir = tmp_path / spec.model_id / spec.revision
    assert not (model_dir / "tokenizer.json").exists()
    assert not list(model_dir.rglob("*.partial"))


def test_a_corrupt_cached_file_is_downloaded_again(tmp_path, respx_mock):
    spec = small_spec()
    routes = mock_files(respx_mock, spec)
    model_dir = ensure_model_files(spec, tmp_path)
    (model_dir / "tokenizer.json").write_bytes(b'{"tokenizer": 2}')  # same size, other bytes
    ensure_model_files(spec, tmp_path)
    assert (model_dir / "tokenizer.json").read_bytes() == CONTENT["tokenizer.json"]
    assert routes["tokenizer.json"].call_count == 2
    assert routes["onnx/model.onnx"].call_count == 1


def test_http_errors_raise_a_user_safe_embedding_error(tmp_path, respx_mock):
    spec = small_spec(**{"tokenizer.json": b"tok"})
    respx_mock.get(url(spec, "tokenizer.json")).mock(return_value=httpx.Response(404))
    with pytest.raises(EmbeddingError, match="HTTP 404 for tokenizer.json"):
        ensure_model_files(spec, tmp_path)
    respx_mock.get(url(spec, "tokenizer.json")).mock(side_effect=httpx.ConnectTimeout("x"))
    with pytest.raises(EmbeddingError, match="ConnectTimeout"):
        ensure_model_files(spec, tmp_path)


def test_leftover_partial_files_are_cleaned_up(tmp_path, respx_mock):
    spec = small_spec()
    mock_files(respx_mock, spec)
    leftover = tmp_path / spec.model_id / spec.revision / "onnx" / ".model.onnx.x.partial"
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b"half")
    ensure_model_files(spec, tmp_path)
    assert not leftover.exists()


def test_concurrent_callers_download_each_file_once(tmp_path, respx_mock):
    spec = small_spec()
    routes = mock_files(respx_mock, spec, delay=0.1)
    errors: list[BaseException] = []

    def run():
        try:
            ensure_model_files(spec, tmp_path)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert all(r.call_count == 1 for r in routes.values())
