"""CPU timings, memory and quantization fidelity for the local embedding models (#20).

Each (model, precision) runs in its own subprocess so peak RSS is not polluted by earlier
models. Results go to `results/timings.json` and `results/timings.md`.

    python -m evals.embedding_eval.bench
"""

import argparse
import gc
import importlib.metadata as md
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import psutil

from evals.embedding_eval.embedders import (
    BATCH_SIZE,
    MODEL_NAMES,
    OnnxEmbedder,
    _download,
    get_embedder,
)

HERE = Path(__file__).resolve().parent
POOL_PATH = HERE / "inputs" / "pool.json"
RESULTS_DIR = HERE / "results"
BENCH_CACHE = HERE / "cache" / "bench"
N_TEXTS = 256
THREAD_SETTINGS: tuple[int | None, ...] = (1, 4, None)
LOCAL_MODELS = tuple(m for m in MODEL_NAMES if not m.startswith("gemini"))
RUNTIME_PACKAGES = ("onnxruntime", "tokenizers", "numpy")


def load_texts(n: int = N_TEXTS) -> tuple[list[str], str]:
    """Realistic document texts and a label saying where they came from."""
    if POOL_PATH.exists():
        pool = json.loads(POOL_PATH.read_text())
        texts = [t["description"] for t in pool if t.get("description")][:n]
        if len(texts) >= n:
            return texts, f"inputs/pool.json (first {n} titles with a description)"
    from curio.seed import _DEMO_MOVIES, _DEMO_SERIES

    descriptions = [str(t["description"]) for t in (*_DEMO_MOVIES, *_DEMO_SERIES)]
    # Seed overviews are one sentence. Join three different ones per text (about the length of a
    # TMDB overview) so the 256 texts are distinct.
    count = len(descriptions)
    texts = [" ".join(descriptions[(i * 7 + j * 13) % count] for j in range(3)) for i in range(n)]
    return texts, f"curio.seed demo descriptions, 3 joined per text, {n} texts"


# --- worker: one model/precision in a fresh process ---------------------------------------


class _PeakRss:
    """Samples this process's RSS in a thread and keeps the maximum."""

    def __init__(self) -> None:
        self._proc = psutil.Process()
        self.peak = self._proc.memory_info().rss
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.peak = max(self.peak, self._proc.memory_info().rss)
            time.sleep(0.01)

    def __enter__(self) -> "_PeakRss":
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()
        self.peak = max(self.peak, self._proc.memory_info().rss)


def _timed_run(embedder: OnnxEmbedder, texts: list[str]) -> float:
    embedder.embed_documents(texts[:BATCH_SIZE])  # warm-up batch
    start = time.perf_counter()
    embedder.embed_documents(texts)
    return (time.perf_counter() - start) * 1000 / len(texts)


def worker(name: str, quantized: bool, vectors_out: Path) -> dict:
    texts, _ = load_texts()
    # Download first so network time and cache writes stay out of load time and RSS.
    _download(name, "model_quantized" if quantized else "model")
    gc.collect()
    proc = psutil.Process()
    rss_before = proc.memory_info().rss

    with _PeakRss() as peak:
        embedder = get_embedder(name, quantized=quantized)
        assert isinstance(embedder, OnnxEmbedder)
        ms_default = _timed_run(embedder, texts)
        vectors = embedder.embed_documents(texts)
    np.save(vectors_out, vectors)
    out = {
        "model": name,
        "precision": "int8" if quantized else "fp32",
        "size_mb": round(embedder.size_bytes / 1e6, 1),
        "files": [f.name for f in embedder.model_files if f.exists()],
        "load_seconds": round(embedder.load_seconds, 2),
        "peak_rss_delta_mb": round((peak.peak - rss_before) / 1e6),
        "ms_per_title": {"default": round(ms_default, 2)},
    }
    del embedder
    gc.collect()
    for threads in (1, 4):
        emb = get_embedder(name, threads=threads, quantized=quantized)
        assert isinstance(emb, OnnxEmbedder)
        out["ms_per_title"][str(threads)] = round(_timed_run(emb, texts), 2)
        del emb
        gc.collect()
    return out


def _run_worker(name: str, quantized: bool) -> tuple[dict, np.ndarray]:
    BENCH_CACHE.mkdir(parents=True, exist_ok=True)
    vectors_path = BENCH_CACHE / f"{name}__{'int8' if quantized else 'fp32'}.npy"
    cmd = [sys.executable, "-m", "evals.embedding_eval.bench", "--worker", name]
    cmd += ["--quantized"] if quantized else []
    cmd += ["--vectors-out", str(vectors_path)]
    with tempfile.TemporaryFile("w+") as stdout:
        subprocess.run(cmd, check=True, stdout=stdout, stderr=subprocess.DEVNULL)
        stdout.seek(0)
        result = json.loads(stdout.read().strip().splitlines()[-1])
    return result, np.load(vectors_path)


# --- parent -------------------------------------------------------------------------------


def cpu_model() -> str:
    for line in Path("/proc/cpuinfo").read_text().splitlines():
        if line.startswith("model name"):
            return line.partition(":")[2].strip()
    return "unknown"


def _dist_name(requirement: str) -> str | None:
    if "extra ==" in requirement:
        return None
    match = re.match(r"[A-Za-z0-9_.-]+", requirement)
    return match.group(0) if match else None


def _dist_size(dist: md.Distribution) -> int:
    return sum(
        p.stat().st_size for f in dist.files or [] if (p := Path(dist.locate_file(f))).is_file()
    )


def installed_sizes() -> dict:
    """Installed bytes of each runtime package alone and with its transitive dependencies."""
    seen: dict[str, int] = {}

    def visit(name: str) -> None:
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            return  # a requirement whose marker excludes this Python (e.g. exceptiongroup)
        key = dist.metadata["Name"].lower().replace("_", "-")
        if key in seen:
            return
        seen[key] = _dist_size(dist)
        for req in dist.requires or []:
            if (dep := _dist_name(req)) is not None:
                visit(dep)

    for pkg in RUNTIME_PACKAGES:
        visit(pkg)
    direct = {p: round(seen[p] / 1e6, 1) for p in RUNTIME_PACKAGES}
    extras = {k: round(v / 1e6, 1) for k, v in seen.items() if k not in RUNTIME_PACKAGES}
    return {
        "direct_mb": direct,
        "transitive_mb": extras,
        "direct_total_mb": round(sum(direct.values()), 1),
        "closure_total_mb": round(sum(seen.values()) / 1e6, 1),
    }


def bench_gemini(texts: list[str]) -> dict:
    from evals.embedding_eval.env import load_key

    try:
        load_key("GEMINI_API_KEY")
    except RuntimeError:
        return {"skipped": "no GEMINI_API_KEY"}
    embedder = get_embedder("gemini-embedding-001")
    try:
        start = time.perf_counter()
        embedder.embed_documents(texts)
        elapsed = time.perf_counter() - start
    except RuntimeError as exc:
        return {"skipped": str(exc)}
    return {
        "total_seconds": round(elapsed, 2),
        "ms_per_title": round(elapsed * 1000 / len(texts), 1),
    }


def fidelity(fp32: np.ndarray, int8: np.ndarray) -> dict:
    cos = np.sum(fp32 * int8, axis=1)
    return {"mean_cosine": round(float(cos.mean()), 5), "min_cosine": round(float(cos.min()), 5)}


def render_markdown(data: dict) -> str:
    lines = [
        "# Embedding CPU timings (#20)",
        "",
        f"- CPU: {data['cpu_model']} ({data['cpu_count']} logical cores)",
        f"- Generated: {data['generated_at']}",
        f"- Texts: {data['n_texts']} documents from {data['text_source']}; "
        f"batch {BATCH_SIZE}, max 512 tokens, one warm-up batch before timing",
        "- `default` = onnxruntime's default thread count (all cores)",
        "",
        "## Local models",
        "",
        "| model | precision | size MB | load s | peak RSS +MB | ms/title t=1 | t=4 | default "
        "| cos vs fp32 mean | min |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in data["local"]:
        fid = r.get("fidelity_vs_fp32")
        t = r["ms_per_title"]
        lines.append(
            f"| {r['model']} | {r['precision']} | {r['size_mb']:.0f} | {r['load_seconds']} "
            f"| {r['peak_rss_delta_mb']} | {t['1']} | {t['4']} | {t['default']} "
            f"| {fid['mean_cosine'] if fid else '-'} | {fid['min_cosine'] if fid else '-'} |"
        )
    g = data["gemini"]
    lines += ["", "## Gemini (reference)", ""]
    if "skipped" in g:
        lines.append(f"Skipped: {g['skipped']}")
    else:
        lines.append(
            f"`gemini-embedding-001`: {g['ms_per_title']} ms/title wall clock "
            f"({g['total_seconds']} s for {data['n_texts']} texts, batches of 100, one run)."
        )
    s = data["runtime_install_size"]
    extras = ", ".join(f"{k} {v}" for k, v in s["transitive_mb"].items())
    lines += [
        "",
        "## Installed size of production runtime deps",
        "",
        "| package | MB |",
        "| --- | ---: |",
        *(f"| {p} | {mb} |" for p, mb in s["direct_mb"].items()),
        f"| **sum of the three** | **{s['direct_total_mb']}** |",
        "",
        f"With transitive dependencies ({extras}): "
        f"{s['closure_total_mb']} MB. Some of these may already be installed in production "
        "(e.g. numpy via pgvector).",
        "",
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--worker", choices=LOCAL_MODELS, help="internal: run one model")
    parser.add_argument("--quantized", action="store_true", help="internal")
    parser.add_argument("--vectors-out", type=Path, help="internal")
    args = parser.parse_args(argv)
    if args.worker:
        print(json.dumps(worker(args.worker, args.quantized, args.vectors_out)))
        return 0

    texts, source = load_texts()
    local = []
    for name in LOCAL_MODELS:
        fp32, fp32_vectors = _run_worker(name, quantized=False)
        local.append(fp32)
        print(f"{name} fp32: {fp32['ms_per_title']}", flush=True)
        int8, int8_vectors = _run_worker(name, quantized=True)
        int8["fidelity_vs_fp32"] = fidelity(fp32_vectors, int8_vectors)
        local.append(int8)
        print(f"{name} int8: {int8['ms_per_title']} {int8['fidelity_vs_fp32']}", flush=True)

    data = {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "cpu_model": cpu_model(),
        "cpu_count": os.cpu_count(),
        "n_texts": len(texts),
        "text_source": source,
        "local": local,
        "gemini": bench_gemini(texts),
        "runtime_install_size": installed_sizes(),
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "timings.json").write_text(json.dumps(data, indent=2) + "\n")
    (RESULTS_DIR / "timings.md").write_text(render_markdown(data))
    print(f"wrote {RESULTS_DIR / 'timings.json'} and timings.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
