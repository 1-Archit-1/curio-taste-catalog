"""Score every available model x variant and write the reports in `results/`.

    uv run --group eval python -m evals.embedding_eval.evaluate

Runs the judge first (only for titles without a grade), then computes title -> title, prompt ->
title, mixed-space and profile-writer-swap metrics. Combinations whose vectors are missing are
reported as n/a. Writes `metrics.json`, `summary.md`, `neighbours.md` and `prompts.md`.
"""

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from evals.embedding_eval import judge
from evals.embedding_eval.embed import query_vectors_current, vector_path
from evals.embedding_eval.embedders import MODEL_NAMES
from evals.embedding_eval.metrics import (
    hit_rate_at_k,
    ndcg_at_k,
    overlap_at_k,
    recall_at_k,
    top_k,
)
from evals.embedding_eval.texts import PROFILE_VARIANTS, VARIANTS
from evals.embedding_eval.titles import PROMPTS, matches_filters, query_text

HERE = Path(__file__).parent
INPUTS = HERE / "inputs"
RESULTS = HERE / "results"
NA = "n/a"
MIXED_PAIRS = (
    ("a_soup", "d_profile_genres"),
    ("b_soup_overview", "d_profile_genres"),
    ("b_soup_overview", "c_profile"),
)
Combo = tuple[str, str]  # (model, variant)


def short(variant: str) -> str:
    return variant[0]


def label(combo: Combo) -> str:
    return f"{combo[0]} / {short(combo[1])}"


def fmt(value: float | None) -> str:
    return NA if value is None else f"{value:.3f}"


def mean(values: list[float]) -> float | None:
    return float(np.mean(values)) if values else None


def cell(title: dict[str, Any]) -> str:
    text = f"{title['name']} ({title['year']})" if title["year"] else title["name"]
    return text.replace("|", "\\|")


def md_table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join(["---"] * len(header)) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines) + "\n"


class Data:
    """Pool, recs and all vectors found on disk."""

    def __init__(self) -> None:
        self.pool: list[dict[str, Any]] = json.loads((INPUTS / "pool.json").read_text())
        self.recs: dict[str, list[str]] = json.loads((INPUTS / "recs.json").read_text())
        self.index = {t["key"]: i for i, t in enumerate(self.pool)}
        self.by_key = {t["key"]: t for t in self.pool}
        types = np.array([t["media_type"] for t in self.pool])
        self.masks = {mt: types == mt for mt in ("movie", "tv")}
        self.anchor_rows = np.array(
            [i for i, t in enumerate(self.pool) if "anchor" in t["roles"]], dtype=int
        )
        self.anchor_keys = [self.pool[i]["key"] for i in self.anchor_rows]
        self.prompt_masks = {
            p["id"]: self.masks[p["media_type"]]
            & np.array([matches_filters(t, p.get("filters", {})) for t in self.pool])
            for p in PROMPTS
        }
        self.docs: dict[Combo, np.ndarray] = {}
        self.alts: dict[Combo, np.ndarray] = {}
        self.queries: dict[str, np.ndarray] = {}
        for model in MODEL_NAMES:
            path = vector_path(model, "", "query")
            # A query file embedded from other texts than the current ones counts as missing.
            if query_vectors_current(model):
                self.queries[model] = self._checked(np.load(path), len(PROMPTS), path)
            for variant in VARIANTS:
                doc = vector_path(model, variant, "doc")
                if doc.exists():
                    self.docs[(model, variant)] = self._checked(np.load(doc), len(self.pool), doc)
                alt = vector_path(model, f"{variant}_alt", "doc")
                if alt.exists():
                    self.alts[(model, variant)] = self._checked(
                        np.load(alt), len(self.anchor_rows), alt
                    )

    @staticmethod
    def _checked(vectors: np.ndarray, rows: int, path: Path) -> np.ndarray:
        if vectors.shape[0] != rows:
            raise RuntimeError(f"{path.name} has {vectors.shape[0]} rows, expected {rows}")
        return vectors

    def neighbours(self, docs: np.ndarray, queries: np.ndarray, rows: np.ndarray, k: int) -> dict:
        """Top-`k` pool rows per anchor (same media type, never itself), by anchor key."""
        out: dict[str, list[int]] = {}
        for media_type, mask in self.masks.items():
            pick = [n for n, r in enumerate(rows) if self.pool[r]["media_type"] == media_type]
            if not pick:
                continue
            found = top_k(docs, queries[pick], k, mask, exclude_idx=rows[pick])
            for n, ids in zip(pick, found, strict=True):
                out[self.pool[rows[n]]["key"]] = [int(i) for i in ids]
        return out


def title_to_title(data: Data) -> tuple[dict, dict[Combo, dict[str, list[int]]]]:
    """hit@5 and recall@10 against TMDB recs, per combo; plus each combo's top-10 lists."""
    results: dict[str, dict[str, Any]] = {}
    neighbours: dict[Combo, dict[str, list[int]]] = {}
    for combo, docs in data.docs.items():
        neigh = data.neighbours(docs, docs[data.anchor_rows], data.anchor_rows, 10)
        neighbours[combo] = neigh
        hits: dict[str, list[float]] = defaultdict(list)
        recalls: dict[str, list[float]] = defaultdict(list)
        for key, ids in neigh.items():
            rec_rows = {data.index[r] for r in data.recs.get(key, [])}
            if not rec_rows:
                continue
            groups = ("all", data.by_key[key]["media_type"])
            for g in groups:
                hits[g].append(hit_rate_at_k(ids, rec_rows, 5))
                recalls[g].append(recall_at_k(ids, rec_rows, 10))
        results.setdefault(combo[0], {})[combo[1]] = {
            "hit@5": {g: mean(v) for g, v in hits.items()},
            "recall@10": {g: mean(v) for g, v in recalls.items()},
            "anchors": {g: len(v) for g, v in hits.items()},
        }
    return results, neighbours


def random_baseline(data: Data) -> dict[str, dict[str, float | None]]:
    """Expected hit@5 and recall@10 for random neighbours of the same media type."""
    hit: dict[str, list[float]] = defaultdict(list)
    recall: dict[str, list[float]] = defaultdict(list)
    sizes = {mt: int(m.sum()) for mt, m in data.masks.items()}
    for key in data.anchor_keys:
        recs = len(set(data.recs.get(key, [])))
        if not recs:
            continue
        mt = data.by_key[key]["media_type"]
        share = recs / (sizes[mt] - 1)
        for g in ("all", mt):
            hit[g].append(share)  # E[|top-5 ∩ recs|] / 5
            recall[g].append(10 * share / min(10, recs))
    return {
        "hit@5": {g: mean(v) for g, v in hit.items()},
        "recall@10": {g: mean(v) for g, v in recall.items()},
    }


def prompt_neighbours(data: Data) -> dict[Combo, dict[str, list[int]]]:
    """Top-10 pool rows per prompt id, for combos with both document and query vectors."""
    out: dict[Combo, dict[str, list[int]]] = {}
    for combo, docs in data.docs.items():
        if combo[0] not in data.queries:
            continue
        queries = data.queries[combo[0]]
        per_prompt = {}
        for n, prompt in enumerate(PROMPTS):
            found = top_k(docs, queries[n : n + 1], 10, data.prompt_masks[prompt["id"]])
            per_prompt[prompt["id"]] = [int(i) for i in found[0]]
        out[combo] = per_prompt
    return out


def prompt_scores(
    data: Data,
    neighbours: dict[Combo, dict[str, list[int]]],
    grades: dict[str, dict[str, int]],
) -> dict[str, dict[str, Any]]:
    """nDCG@10, precision@10 and strict precision@10 per combo, prompt and prompt type."""
    judged = judge.judged_prompts()
    results: dict[str, dict[str, Any]] = {}
    for combo, per_prompt in neighbours.items():
        scores: dict[str, dict[str, float]] = {}
        for prompt in judged:
            pid = prompt["id"]
            keys = [data.pool[i]["key"] for i in per_prompt[pid]]
            graded = grades.get(pid, {})
            if any(k not in graded for k in keys):
                continue
            ranked = [graded[k] for k in keys]
            scores[pid] = {
                "ndcg@10": ndcg_at_k(ranked, 10, list(graded.values())),
                "precision@10": sum(g >= 1 for g in ranked) / 10,
                "strict_precision@10": sum(g == 2 for g in ranked) / 10,
            }
        complete = len(scores) == len(judged)
        by_type: dict[str, dict[str, float | None]] = {}
        for ptype in sorted({p["prompt_type"] for p in judged}):
            ids = [p["id"] for p in judged if p["prompt_type"] == ptype]
            by_type[ptype] = _macro([scores[i] for i in ids if i in scores], len(ids))
        results.setdefault(combo[0], {})[combo[1]] = {
            **_macro(list(scores.values()), len(judged)),
            "by_type": by_type,
            "per_prompt": scores,
            "complete": complete,
        }
    return results


def _macro(rows: list[dict[str, float]], expected: int) -> dict[str, float | None]:
    """Macro-average, or None for every metric if any of the `expected` prompts is missing."""
    names = ("ndcg@10", "precision@10", "strict_precision@10")
    if len(rows) < expected or not rows:
        return dict.fromkeys(names)
    return {n: float(np.mean([r[n] for r in rows])) for n in names}


def mixed_space(data: Data, neighbours: dict[Combo, dict[str, list[int]]]) -> dict:
    """Anchors embedded with variant X, searched in a pool embedded with variant Y."""
    results: dict[str, dict[str, Any]] = {}
    for model in MODEL_NAMES:
        for x, y in MIXED_PAIRS:
            if (model, x) not in data.docs or (model, y) not in data.docs:
                continue
            mixed = data.neighbours(
                data.docs[(model, y)], data.docs[(model, x)][data.anchor_rows], data.anchor_rows, 5
            )
            hits, overlaps = [], []
            for key, ids in mixed.items():
                rec_rows = {data.index[r] for r in data.recs.get(key, [])}
                if rec_rows:
                    hits.append(hit_rate_at_k(ids, rec_rows, 5))
                overlaps.append(overlap_at_k(ids, neighbours[(model, y)][key], 5))
            results.setdefault(model, {})[f"{x}->{y}"] = {
                "hit@5": mean(hits),
                "overlap@5": mean(overlaps),
            }
    return results


def writer_swap(data: Data, neighbours: dict[Combo, dict[str, list[int]]]) -> dict:
    """Anchors' alt-LLM profile vectors searched against the main pool."""
    results: dict[str, dict[str, Any]] = {}
    for (model, variant), alt in data.alts.items():
        if (model, variant) not in data.docs:
            continue
        docs = data.docs[(model, variant)]
        swapped = data.neighbours(docs, alt, data.anchor_rows, 5)
        hits, overlaps = [], []
        for key, ids in swapped.items():
            rec_rows = {data.index[r] for r in data.recs.get(key, [])}
            if rec_rows:
                hits.append(hit_rate_at_k(ids, rec_rows, 5))
            overlaps.append(overlap_at_k(ids, neighbours[(model, variant)][key], 5))
        results.setdefault(model, {})[variant] = {
            "overlap@5": mean(overlaps),
            "hit@5": mean(hits),
            "mean_cosine": float(np.mean(np.sum(alt * docs[data.anchor_rows], axis=1))),
        }
    return results


# --- reports ----------------------------------------------------------------------------------


def grid(
    title: str,
    get: Any,
    models: tuple[str, ...] = MODEL_NAMES,
    variants: tuple[str, ...] = VARIANTS,
) -> str:
    """Rows = model, columns = variant. `get(model, variant)` returns a string or None."""
    rows = [[m] + [get(m, v) or NA for v in variants] for m in models]
    return f"### {title}\n\n" + md_table(
        ["model"] + [short(v) + " " + v[2:] for v in variants], rows
    )


def nested(tree: dict, *path: str) -> Any:
    for part in path:
        if not isinstance(tree, dict) or part not in tree:
            return None
        tree = tree[part]
    return tree


def prompts_table() -> str:
    rows = [
        [
            p["id"],
            p["media_type"],
            p["prompt_type"],
            p["text"],
            query_text(p) if query_text(p) != p["text"] else "",
            json.dumps(p["filters"]) if p.get("filters") else "",
        ]
        for p in PROMPTS
    ]
    return md_table(["id", "media", "type", "text", "query_text", "filters"], rows)


def summary_md(metrics: dict, times: dict) -> str:
    tt, pt = metrics["title_to_title"], metrics["prompt_to_title"]

    def fnum(tree: dict, *path: str) -> str | None:
        value = nested(tree, *path)
        return None if value is None else fmt(value)

    def split(model: str, variant: str) -> str | None:
        movie = fnum(tt, model, variant, "hit@5", "movie")
        series = fnum(tt, model, variant, "hit@5", "tv")
        return None if movie is None else f"{movie} / {series}"

    base = metrics["random_baseline"]
    out = [
        "# Embedding eval summary (#20)\n",
        "## How to read this\n",
        "Each table has one row per embedding model and one column per embedded-text variant "
        "(a = genres/keywords/director, b = production text with overview, c = LLM profile, "
        "d = profile + genres, e = a + overview without title name or year). "
        "TMDB recommendations are a noisy proxy for taste similarity: "
        "they reflect co-viewing and popularity, so even a good model scores well below 1. "
        "The prompt judgments come from an LLM (`gemini-3.5-flash-lite`) that sees only TMDB "
        "facts (name, year, genres, keywords, overview, language, runtime), never the profile. "
        "Prompts are embedded and judged as their soft `query_text`; hard filters narrow the "
        "candidate pool for every model and variant, as the SQL filters do in production. "
        "Use differences between rows and columns, not absolute values. n/a means the vectors "
        "or grades for that cell do not exist.\n",
        f"Pool: {metrics['pool']['titles']} titles, {metrics['pool']['anchors']} anchors, "
        f"{metrics['pool']['prompts_judged']} judged prompts "
        f"({metrics['judge']['graded_titles']} graded titles). Reports: "
        "[neighbours.md](neighbours.md), [prompts.md](prompts.md)"
        + (", [timings.md](timings.md)" if (RESULTS / "timings.md").exists() else "")
        + ".\n",
        "## Prompts\n",
        prompts_table(),
        "## Title to title (against TMDB recommendations)\n",
        grid("hit@5 (all anchors)", lambda m, v: fnum(tt, m, v, "hit@5", "all")),
        grid("recall@10 (all anchors)", lambda m, v: fnum(tt, m, v, "recall@10", "all")),
        grid("hit@5, movies / series", split),
        f"Random baseline: hit@5 {fmt(base['hit@5']['all'])} (movies "
        f"{fmt(base['hit@5'].get('movie'))}, series {fmt(base['hit@5'].get('tv'))}), "
        f"recall@10 {fmt(base['recall@10']['all'])}.\n",
        "## Prompt to title (LLM-judged)\n",
        grid("nDCG@10 (macro over prompts)", lambda m, v: fnum(pt, m, v, "ndcg@10")),
        grid("precision@10 (grade >= 1)", lambda m, v: fnum(pt, m, v, "precision@10")),
        grid("strict precision@10 (grade = 2)", lambda m, v: fnum(pt, m, v, "strict_precision@10")),
        "### nDCG@10 by prompt type\n",
    ]
    for ptype in sorted({p["prompt_type"] for p in judge.judged_prompts()}):
        count = sum(p["prompt_type"] == ptype for p in judge.judged_prompts())
        out.append(
            grid(
                f"{ptype} ({count} prompts)",
                lambda m, v, t=ptype: fnum(pt, m, v, "by_type", t, "ndcg@10"),
            ).replace("### ", "#### ")
        )
    ms = metrics["mixed_space"]
    rows = []
    for model in MODEL_NAMES:
        row = [model]
        for x, y in MIXED_PAIRS:
            for name in ("hit@5", "overlap@5"):
                row.append(fnum(ms, model, f"{x}->{y}", name) or NA)
        rows.append(row)
    header = ["model"] + [
        f"{short(x)}→{short(y)} {n}" for x, y in MIXED_PAIRS for n in ("hit@5", "overlap@5")
    ]
    out += [
        "## Mixed space (titles without a profile among profile-embedded titles)\n",
        "Anchors embedded with the first variant, searched against the pool embedded with the "
        "second. overlap@5 is the share of top-5 neighbours shared with the same-variant "
        "search of the second variant.\n",
        md_table(header, rows),
    ]
    ws = metrics["profile_writer_swap"]
    rows = []
    for model in MODEL_NAMES:
        for variant in PROFILE_VARIANTS:
            if nested(ws, model, variant) is None:
                rows.append([f"{model} / {short(variant)}"] + [NA] * 4)
                continue
            rows.append(
                [
                    f"{model} / {short(variant)}",
                    fnum(ws, model, variant, "overlap@5") or NA,
                    fnum(ws, model, variant, "hit@5") or NA,
                    fnum(tt, model, variant, "hit@5", "all") or NA,
                    fnum(ws, model, variant, "mean_cosine") or NA,
                ]
            )
    out += [
        "## Profile-writer swap\n",
        "Anchors embedded from profiles written by the alt model "
        f"(`{metrics['profile_writer_swap_models']['alt']}`) instead of "
        f"`{metrics['profile_writer_swap_models']['main']}`, searched against the main pool.\n",
        md_table(
            [
                "model / variant",
                "overlap@5 with main",
                "hit@5 (alt)",
                "hit@5 (main)",
                "mean cosine",
            ],
            rows,
        ),
        "## Embedding wall time\n",
        f"Seconds to embed the {metrics['pool']['titles']}-title pool (`query` is the "
        f"{len(PROMPTS)} prompts, `*_alt` the {metrics['pool']['anchors']} anchors). "
        "Gemini times include network waits and quota back-off.\n",
    ]
    keys = ["query", *VARIANTS, *(f"{v}_alt" for v in PROFILE_VARIANTS)]
    rows = [
        [m] + [f"{times[m][k]:.1f}" if k in times.get(m, {}) else NA for k in keys]
        for m in MODEL_NAMES
    ]
    out.append(md_table(["model", *keys], rows))
    return "\n".join(out)


def neighbours_md(data: Data, neighbours: dict[Combo, dict[str, list[int]]]) -> str:
    out = [
        "# Title neighbours\n",
        "Top-5 neighbours per anchor and model / variant (a to e as in the summary). "
        "✓ marks a TMDB recommendation of the anchor.\n",
    ]
    for key in data.anchor_keys:
        anchor = data.by_key[key]
        recs = set(data.recs.get(key, []))
        out.append(f"## {cell(anchor)} ({anchor['media_type']}, {len(recs)} TMDB recs)\n")
        rows = []
        for combo, neigh in neighbours.items():
            names = [
                cell(data.pool[i]) + (" ✓" if data.pool[i]["key"] in recs else "")
                for i in neigh[key][:5]
            ]
            rows.append([label(combo), "; ".join(names)])
        out.append(md_table(["model / variant", "top 5"], rows))
    return "\n".join(out)


def prompts_md(
    data: Data, neighbours: dict[Combo, dict[str, list[int]]], grades: dict[str, dict[str, int]]
) -> str:
    out = [
        "# Prompt results\n",
        "Top-10 per prompt, with the judge's grade (0 not a match, 1 partial, 2 clear match). "
        "`love` is a taste-led control and is not judged (—). ? means not graded yet. Prompts with "
        "a query text or filters are embedded and judged as the query text, over the pool rows "
        "that pass the filters.\n",
    ]
    for prompt in PROMPTS:
        pid = prompt["id"]
        out.append(
            f"## {prompt['text']} (`{pid}`, {prompt['media_type']}, {prompt['prompt_type']})\n"
        )
        if query_text(prompt) != prompt["text"] or prompt.get("filters"):
            filters = json.dumps(prompt.get("filters", {}))
            out.append(f"Query text: {query_text(prompt)!r}. Filters: `{filters}`.\n")
        for combo, per_prompt in neighbours.items():
            rows = []
            for rank, i in enumerate(per_prompt[pid], start=1):
                if pid in judge.UNJUDGED_PROMPTS:
                    grade = "—"
                else:
                    grade = str(grades.get(pid, {}).get(data.pool[i]["key"], "?"))
                rows.append([str(rank), cell(data.pool[i]), grade])
            out.append(f"### {label(combo)}\n")
            out.append(md_table(["#", "title", "grade"], rows))
    return "\n".join(out)


def meta(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text()) if path.exists() else {}


def main() -> int:
    data = Data()
    if not data.docs:
        print("No document vectors found; run embed first.", file=sys.stderr)
        return 1
    neighbours_prompt = prompt_neighbours(data)
    wanted: dict[str, set[str]] = defaultdict(set)
    for per_prompt in neighbours_prompt.values():
        for prompt in judge.judged_prompts():
            wanted[prompt["id"]].update(data.pool[i]["key"] for i in per_prompt[prompt["id"]])
    code = judge.judge_missing(wanted, data.by_key) if wanted else 0
    if code:
        print("Judge incomplete; prompt metrics are n/a where grades are missing.", file=sys.stderr)
    grades = judge.load_judgments()

    tt, neighbours = title_to_title(data)
    times_path = RESULTS / "embed_times.json"
    times = json.loads(times_path.read_text()) if times_path.exists() else {}
    metrics = {
        "pool": {
            "titles": len(data.pool),
            "anchors": len(data.anchor_rows),
            "prompts_judged": len(judge.judged_prompts()),
        },
        "combos": [label(c) for c in data.docs],
        "title_to_title": tt,
        "random_baseline": random_baseline(data),
        "prompt_to_title": prompt_scores(data, neighbours_prompt, grades),
        "mixed_space": mixed_space(data, neighbours),
        "profile_writer_swap": writer_swap(data, neighbours),
        "profile_writer_swap_models": {
            "main": meta(INPUTS / "profiles_meta.json").get("model"),
            "alt": meta(INPUTS / "profiles_alt_meta.json").get("model"),
        },
        "judge": {
            "model": meta(judge.META_PATH).get("model"),
            "graded_titles": sum(len(g) for g in grades.values()),
        },
        "embed_times": times,
    }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "metrics.json").write_text(json.dumps(metrics, indent=1, sort_keys=True) + "\n")
    (RESULTS / "summary.md").write_text(summary_md(metrics, times))
    (RESULTS / "neighbours.md").write_text(neighbours_md(data, neighbours))
    (RESULTS / "prompts.md").write_text(prompts_md(data, neighbours_prompt, grades))
    print(f"Wrote reports for {len(data.docs)} combos to {RESULTS}")
    return code


if __name__ == "__main__":
    sys.exit(main())
