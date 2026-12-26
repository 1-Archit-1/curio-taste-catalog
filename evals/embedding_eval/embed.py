"""Embed the pool, the prompts and the alt-profile anchors with every model and variant.

    uv run --group eval python -m evals.embedding_eval.embed [--force] [--queries-only] \
        [--models ...] [--variants ...]

Writes `cache/vectors/<model>__<variant>__doc.npy` (pool order), `<model>__query.npy` (prompt
order) and `<model>__<variant>_alt__doc.npy` (anchors only, alt profiles, variants c and d).
Next to each query file, `<model>__query.json` stores the embedded query texts; a query file
whose sidecar is missing or differs from the current `titles.query_text` values counts as
missing. `--queries-only` re-embeds just the query files (docs untouched).
Files that exist are skipped unless `--force`. Gemini vectors are cached per 100-text batch under
`cache/vectors/partial/`, so a quota stop resumes without paying for finished batches. Local
models run first, Gemini last. Wall-clock seconds per (model, variant) go to
`results/embed_times.json`.
"""

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

from evals.embedding_eval.embedders import (
    GEMINI_BATCH_SIZE,
    MODEL_NAMES,
    Embedder,
    get_embedder,
)
from evals.embedding_eval.texts import PROFILE_VARIANTS, VARIANTS, variant_text
from evals.embedding_eval.titles import PROMPTS, query_text

HERE = Path(__file__).parent
INPUTS = HERE / "inputs"
VECTORS = HERE / "cache" / "vectors"
PARTIAL = VECTORS / "partial"
TIMES_PATH = HERE / "results" / "embed_times.json"
GEMINI = "gemini-embedding-001"
QUOTA_WAIT_SECONDS = 65
QUOTA_ATTEMPTS = 3
# Free tier: 100 embed requests per minute, and a 100-text batch counts as 100 (rejected
# batches count too). One full batch per call, spaced just over a minute apart, stays under it.
MIN_SECONDS_BETWEEN_CALLS = 62.0
_last_call = 0.0


class QuotaStop(Exception):
    """Gemini kept refusing requests; progress is cached and a rerun resumes."""


def vector_path(model: str, variant: str, side: str) -> Path:
    """Query vectors ignore `variant`; `<variant>_alt` names the alt-profile anchor vectors."""
    if side == "query":
        return VECTORS / f"{model}__query.npy"
    return VECTORS / f"{model}__{variant}__doc.npy"


def query_texts() -> list[str]:
    """The text embedded for each prompt, in `PROMPTS` order."""
    return [query_text(p) for p in PROMPTS]


def query_meta_path(model: str) -> Path:
    return VECTORS / f"{model}__query.json"


def query_vectors_current(model: str) -> bool:
    """Whether `model`'s query file exists and was embedded from the current query texts."""
    meta = query_meta_path(model)
    if not vector_path(model, "", "query").exists() or not meta.exists():
        return False
    return json.loads(meta.read_text()).get("texts") == query_texts()


def _write_query_meta(model: str) -> None:
    texts = query_texts()
    digest = hashlib.sha256("\x00".join(texts).encode()).hexdigest()
    query_meta_path(model).write_text(
        json.dumps({"sha256": digest, "texts": texts}, indent=1, ensure_ascii=False) + "\n"
    )


def _load(name: str) -> dict[str, str]:
    path = INPUTS / name
    return json.loads(path.read_text()) if path.exists() else {}


def _pace(texts: int) -> None:
    """Sleep until a call of `texts` texts fits the free-tier per-minute quota."""
    global _last_call
    wait = _last_call + MIN_SECONDS_BETWEEN_CALLS * texts / 100 - time.monotonic()
    time.sleep(max(0.0, wait))
    _last_call = time.monotonic()


def _embed_gemini(embedder: Embedder, texts: list[str], side: str, tag: str) -> np.ndarray:
    """Embed `texts` in batches, caching each finished batch under `partial/<tag>/`."""
    chunk_dir = PARTIAL / tag
    chunk_dir.mkdir(parents=True, exist_ok=True)
    parts = []
    for start in range(0, len(texts), GEMINI_BATCH_SIZE):
        chunk = texts[start : start + GEMINI_BATCH_SIZE]
        digest = hashlib.sha256("\x00".join(chunk).encode()).hexdigest()[:10]
        cached = chunk_dir / f"{start:05d}_{digest}.npy"
        if cached.exists():
            parts.append(np.load(cached))
            continue
        for attempt in range(1, QUOTA_ATTEMPTS + 1):
            _pace(len(chunk))
            try:
                embed = embedder.embed_queries if side == "query" else embedder.embed_documents
                vectors = embed(chunk)
                break
            except RuntimeError as exc:
                print(f"  {tag}: batch at {start}: {exc} (attempt {attempt})", file=sys.stderr)
                if attempt == QUOTA_ATTEMPTS:
                    raise QuotaStop(f"{tag}: Gemini refused batch at row {start}") from None
                time.sleep(QUOTA_WAIT_SECONDS)
        np.save(cached, vectors)
        parts.append(vectors)
        print(f"  {tag}: {start + len(chunk)}/{len(texts)} embedded", flush=True)
    return np.concatenate(parts)


def _embed(embedder: Embedder, texts: list[str], side: str, tag: str) -> np.ndarray:
    if embedder.name == GEMINI:
        return _embed_gemini(embedder, texts, side, tag)
    if side == "query":
        return embedder.embed_queries(texts)
    return embedder.embed_documents(texts)


def _record_time(model: str, key: str, seconds: float) -> None:
    times = json.loads(TIMES_PATH.read_text()) if TIMES_PATH.exists() else {}
    times.setdefault(model, {})[key] = round(seconds, 2)
    TIMES_PATH.parent.mkdir(parents=True, exist_ok=True)
    TIMES_PATH.write_text(json.dumps(times, indent=1, sort_keys=True) + "\n")


def _jobs(
    variants: list[str],
    pool: list[dict[str, Any]],
    profiles: dict[str, str],
    alt: dict[str, str],
) -> list[tuple[str, str, list[str]]]:
    """(key, side, texts) for each file to produce per model. Key is a variant, `<variant>_alt`
    or `query`."""
    jobs = [("query", "query", query_texts())]
    anchors = [t for t in pool if "anchor" in t["roles"]]
    have_profiles = all(t["key"] in profiles for t in pool)
    have_alt = all(t["key"] in alt for t in anchors)
    for variant in variants:
        needs_profile = variant in PROFILE_VARIANTS
        if needs_profile and not have_profiles:
            missing = sum(t["key"] not in profiles for t in pool)
            print(f"skip {variant}: {missing} pool titles have no profile yet", file=sys.stderr)
            continue
        jobs.append((variant, "doc", [variant_text(t, variant, profiles) for t in pool]))
    for variant in variants:
        if variant not in PROFILE_VARIANTS:
            continue
        if not have_alt:
            print(f"skip {variant}_alt: anchors lack alt profiles", file=sys.stderr)
            continue
        jobs.append((f"{variant}_alt", "doc", [variant_text(t, variant, alt) for t in anchors]))
    return jobs


def run(force: bool, models: list[str], variants: list[str], queries_only: bool = False) -> int:
    pool = json.loads((INPUTS / "pool.json").read_text())
    profiles, alt = _load("profiles.json"), _load("profiles_alt.json")
    jobs = _jobs(variants, pool, profiles, alt)
    if queries_only:
        jobs = [job for job in jobs if job[1] == "query"]
    VECTORS.mkdir(parents=True, exist_ok=True)
    ordered = sorted(models, key=lambda m: (m == GEMINI, MODEL_NAMES.index(m)))
    for model in ordered:
        todo = []
        for key, side, texts in jobs:
            path = vector_path(model, key, side)
            current = query_vectors_current(model) if side == "query" else path.exists()
            if current and not (force or (queries_only and side == "query")):
                print(f"{model} / {key}: cached")
            else:
                todo.append((key, side, texts, path))
        if not todo:
            continue
        embedder = get_embedder(model)
        for key, side, texts, path in todo:
            tag = f"{model}__{'query' if side == 'query' else key}"
            if force:
                for stale in (PARTIAL / tag).glob("*.npy"):
                    stale.unlink()
            start = time.perf_counter()
            try:
                vectors = _embed(embedder, texts, side, tag)
            except QuotaStop as exc:
                print(
                    f"Stopped: {exc}. Finished batches are cached in {PARTIAL}; rerun to resume. "
                    "Evaluation will report the missing combinations as n/a.",
                    file=sys.stderr,
                )
                return 2
            seconds = time.perf_counter() - start
            if vectors.shape[0] != len(texts) or not np.allclose(
                np.linalg.norm(vectors, axis=1), 1.0, atol=1e-4
            ):
                raise RuntimeError(f"{model} / {key}: unexpected vectors {vectors.shape}")
            np.save(path, vectors.astype(np.float32))
            if side == "query":
                _write_query_meta(model)
            _record_time(model, key, seconds)
            print(f"{model} / {key}: {vectors.shape} in {seconds:.1f}s", flush=True)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="re-embed even if the file exists")
    parser.add_argument(
        "--queries-only", action="store_true", help="re-embed only the query vectors"
    )
    parser.add_argument("--models", nargs="+", choices=MODEL_NAMES, default=list(MODEL_NAMES))
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    args = parser.parse_args()
    sys.exit(run(args.force, args.models, args.variants, args.queries_only))


if __name__ == "__main__":
    main()
