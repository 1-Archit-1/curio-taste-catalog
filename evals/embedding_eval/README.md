# Embedding model & title profile eval (#20)

Compares embedding models and embedded-text variants for Curio's title vectors, so the
decision in the #20 ADR is backed by side-by-side neighbour and prompt-match results.

Everything here is eval-only. Its dependencies live in the `eval` dependency group, which
neither `uv sync` (default groups) nor the Docker image installs.

## Running

Keys come from `.env.fixtures` at the repo root (`TMDB_API_KEY`, `GEMINI_API_KEY`). They are
read from the environment only, never written to any file or log.

```bash
uv sync --group eval
uv run --group eval python -m evals.embedding_eval.build_pool   # 1. TMDB pool  -> inputs/
uv run --group eval python -m evals.embedding_eval.profiles     # 2. LLM profiles -> inputs/
uv run --group eval python -m evals.embedding_eval.embed        # 3. vectors -> cache/vectors/
uv run --group eval python -m evals.embedding_eval.evaluate     # 4. metrics -> results/
uv run --group eval python -m evals.embedding_eval.bench        # CPU timings -> results/
```

Each step caches its output and skips work already done, so reruns are cheap. Pass
`--force` to redo a step.

## Layout

| Path | Committed | Contents |
| --- | --- | --- |
| `titles.py` | yes | Anchor titles, prompts (`text`, optional `query_text` and `filters`), and TMDB retrieval hints for each prompt |
| `inputs/` | yes | Hydrated pool, TMDB recommendations, LLM profiles (frozen inputs) |
| `cache/` | no (gitignored) | Downloaded ONNX models, vectors, raw responses |
| `results/` | yes | Metrics JSON and Markdown reports |

## Data contracts

A title key is the string `f"{media_type}:{tmdb_id}"`, e.g. `movie:807`, `tv:95396`.

- `inputs/pool.json`: list of title objects, one per key, sorted by key:
  `{key, media_type, tmdb_id, name, year, genres, keywords, directors, description,
  vote_count, popularity, original_language, runtime, roles}`.
  `roles` is a sorted list drawn from `anchor`, `rec`, `prompt:<prompt_id>`, `distractor`.
- `inputs/recs.json`: `{anchor_key: [rec_key, ...]}`, TMDB recommendations page 1 for each
  anchor, in TMDB order. Only keys that are in the pool.
- `inputs/profiles.json`: `{key: profile_text}` for every pool title.
- `inputs/profiles_meta.json`: `{model, temperature, batch_size, system_prompt,
  user_template, generated_at}`.
- `inputs/profiles_alt.json` / `inputs/profiles_alt_meta.json`: same, written by a second
  LLM for anchors only (tests whether the profile-writing model matters).
- `cache/vectors/<model>__<variant>__<side>.npy`: float32, L2-normalized, row order matches
  `pool.json` (`side=doc`) or `titles.PROMPTS` (`side=query`).
- `cache/vectors/<model>__query.json`: the query texts the `__query.npy` was embedded from. A
  missing file or a mismatch with the current `titles.query_text` values counts as a missing
  query file (it is re-embedded by `embed` and n/a in `evaluate`).

## Variants (embedded text)

- `a_soup`: genres, keywords, director/creator
- `b_soup_overview`: exactly `curio.services.media.embedding_text` (the #4 production default)
- `c_profile`: the LLM-written profile
- `d_profile_genres`: the profile plus genres
- `e_soup_overview`: the `a_soup` lines followed by the overview (no title name, no year)
- `f_profile_soup`: the profile, then the `a_soup` lines (genres, keywords, director)

## Models

- `granite-r2`: `ibm-granite/granite-embedding-english-r2`, 149M params, 768-d (ONNX)
- `granite-small-r2`: `ibm-granite/granite-embedding-small-english-r2`, 47M params, 384-d (ONNX)
- `embeddinggemma-300m`: `google/embeddinggemma-300m` via an ungated ONNX mirror, 768-d
- `gemini-embedding-001`: Gemini API at 768-d, the reference

## Results and decision

The decision is recorded in [ADR 0011](../../docs/adr/0011-local-embedding-model.md): `embeddinggemma-300m`, run locally, with variant `e_soup_overview`. No LLM profiles.

- `results/summary.md`: headline tables (similar titles vs TMDB recommendations, prompt match graded by an LLM judge, mixed-space and profile-writer tests).
- `results/neighbours.md`, `results/prompts.md`: the lists behind the numbers.
- `results/manual_review.md`: a 0–5 manual score for every `embeddinggemma-300m` list (round 1 blind).
- `results/timings.md`: CPU time, memory and size per model.

Limits:
- **Gemini reference missing.** `gemini-embedding-001` has no scores: the free tier allows 1,000 embedded texts a day, and the full grid needs about 6,900.
- **Grading is by LLMs.** The judge is `gemini-3.5-flash-lite` and sees TMDB facts only. TMDB recommendations reflect co-watching more than likeness.
- **Profile models.** Profiles were written by `gemini-3.5-flash-lite`, with `gemini-3.1-flash-lite` used for the writer-swap test. `gemini-2.5-flash` isn't available to new keys.
