"""Ranking metrics for the embedding eval. Pure functions, numpy only."""

import math
from collections.abc import Collection, Sequence

import numpy as np


def top_k(
    doc_vecs: np.ndarray,
    query_vecs: np.ndarray,
    k: int,
    candidate_mask: np.ndarray,
    exclude_idx: Sequence[int] | np.ndarray | None = None,
) -> np.ndarray:
    """Indices of the `k` most similar candidate documents per query, best first.

    Vectors are L2-normalized, so cosine similarity is the dot product. `candidate_mask` is a
    boolean `(n_docs,)` array of rows that may be returned. `exclude_idx` gives one doc row per
    query to leave out (for example the anchor itself); -1 means exclude nothing. Returns a
    `(n_queries, min(k, n_candidates))` int array. Ties keep the lower row index first.
    """
    scores = np.atleast_2d(query_vecs) @ doc_vecs.T
    scores = np.where(candidate_mask[None, :], scores, -np.inf)
    if exclude_idx is not None:
        exclude = np.asarray(exclude_idx)
        rows = np.flatnonzero(exclude >= 0)
        scores[rows, exclude[rows]] = -np.inf
    available = int(np.isfinite(scores).sum(axis=1).min())
    width = min(k, available)
    order = np.argsort(-scores, axis=1, kind="stable")
    return order[:, :width]


def hit_rate_at_k(
    neighbours: Sequence[int | str], relevant: Collection[int | str], k: int
) -> float:
    """Share of the top `k` neighbours that are relevant: |top-k ∩ relevant| / k."""
    return len(set(neighbours[:k]) & set(relevant)) / k


def recall_at_k(neighbours: Sequence[int | str], relevant: Collection[int | str], k: int) -> float:
    """|top-k ∩ relevant| / min(k, |relevant|), so a perfect list scores 1 even with many recs."""
    if not relevant:
        return 0.0
    return len(set(neighbours[:k]) & set(relevant)) / min(k, len(set(relevant)))


def _dcg(grades: Sequence[int], k: int) -> float:
    return sum(g / math.log2(i + 2) for i, g in enumerate(grades[:k]))


def ndcg_at_k(grades: Sequence[int], k: int, ideal_grades: Sequence[int] | None = None) -> float:
    """nDCG with linear gain (0/1/2) over `grades`, the grades of the ranked list.

    `ideal_grades` are the grades of every judged title for the prompt; the ideal ranking is
    those sorted high to low. Defaults to `grades` themselves. Returns 0.0 if the ideal is 0.
    """
    ideal = sorted(grades if ideal_grades is None else ideal_grades, reverse=True)
    best = _dcg(ideal, k)
    return _dcg(grades, k) / best if best > 0 else 0.0


def overlap_at_k(a: Sequence[int | str], b: Sequence[int | str], k: int) -> float:
    """|top-k of a ∩ top-k of b| / k."""
    return len(set(a[:k]) & set(b[:k])) / k
