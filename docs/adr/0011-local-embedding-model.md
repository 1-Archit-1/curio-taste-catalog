# 11. Title embeddings use a local model on metadata text

Status: Accepted. Settles the embedding questions left open by [ADR 0008](0008-preset-prompts-compile-to-recipes.md) §5 and §8. Replaces the Gemini embedder from #4.

## Context

Curio embeds every title once into a shared pgvector column on `media_items`. The scorer (ADR 0008 §5, #7) and the agent's taste-similarity tool (#8) compare a user's titles and a preset's mood text against those vectors.

#4 embedded titles with `gemini-embedding-001`, paid for by the requesting user's Gemini key. That has three problems:

- Every vector in the column must come from the same model, so users whose LLM is OpenAI, Anthropic or OpenRouter can't embed anything, and the baseline (#7) can't run for them.
- The baseline is meant to call no chat LLM (ADR 0008 §6), but it would still need a key-based API for embeddings and would pause whenever that key failed.
- On Gemini's free tier, embeddings are limited to 1,000 texts per day, and each text in a batch counts once. Hydrating a few thousand titles would take days.

The embedded text was also untested. The #4 default included the title name, which pulls titles toward others with similar names (Drive (2011) next to Drive (1997) and Fast Five).

#20 compared three local ONNX models (`granite-embedding-english-r2`, `granite-embedding-small-english-r2`, `embeddinggemma-300m`) and six text variants on 1,717 TMDB titles. Method, data and full results are in [`evals/embedding_eval/`](../../evals/embedding_eval/), especially `results/summary.md`. The measures were:

- **Similar titles:** top-5 neighbours of 73 anchor titles, scored against TMDB's recommendations for each anchor (a weak proxy, since those come from co-watching), plus a manual 0–5 review of every list.
- **Prompt match:** 11 preset-style prompts embedded as queries and graded 0/1/2 by an LLM judge that saw only TMDB facts.
- **Cost:** CPU time, memory and size.

`gemini-embedding-001` was meant to be the reference, but the free-tier quota stopped it before it covered the pool, so it has no scores.

## Decision

### 1. Model: `embeddinggemma-300m`, run locally in the worker

`embeddinggemma-300m` was the best local model at prompt matching with every text variant:

| | nDCG@10 | precision@10 |
| --- | ---: | ---: |
| `embeddinggemma-300m` | 0.73–0.77 | 0.83–0.89 |
| `granite-embedding-english-r2` | 0.56–0.67 | 0.66–0.78 |
| `granite-embedding-small-english-r2` | 0.56–0.68 | 0.66–0.78 |

All three were about equal on similar titles.

It runs on `onnxruntime` and `tokenizers`, with no PyTorch, using the fp32 ONNX export (`onnx-community/embeddinggemma-300m-ONNX`, `onnx/model.onnx`, 768 dimensions).

- **Speed:** on an 8-core laptop CPU (Ryzen 9 6900HS, 4 threads) it takes about 45 ms per title, so 1,000 titles take under a minute. That's fine for background jobs.
- **Memory:** a loaded model adds about 1.3 GB to a process.
- **Size:** the weights are 1.26 GB on disk, and the runtime libraries add about 134 MB to the image.

The int8 export is 331 MB and its vectors are almost the same as fp32 (mean cosine 0.994). On this CPU it was slower, though, and used more memory, so fp32 is the default.

Vectors stay at 768 dimensions and are L2-normalized, so the `media_items` column type is unchanged.

**Prompts.** Prompt text and mood text are embedded on the query side with the model's retrieval prompt, `task: search result | query: <text>`. Titles use `title: none | text: <text>`. Query embedding is also local, so scoring a preset needs no key.

**License.** EmbeddingGemma is distributed under Google's Gemma Terms of Use, not an OSI license. Curio doesn't ship the weights: the worker downloads them at first use from a pinned Hugging Face revision into a cache volume. The README carries the Gemma notice. Operators who need an Apache 2.0 model can swap in `granite-embedding-english-r2`. The swap is a settings change plus a re-embed, at a cost in prompt-match quality.

### 2. Embedded text: metadata and overview, without the title name

Each title is embedded from:

```
Genres: <genres>
Keywords: <TMDB keywords>
Director: <directors, or creators for series>
<TMDB overview>
```

The name and year are left out.

On similar titles this text tied the metadata-only variant: hit@5 against TMDB recommendations was 0.641 against 0.647, and the manual review scores were 3.59 and 3.67 out of 5. On prompts it was within 0.01 nDCG of the best variant.

Metadata-only was rejected because 12% of the pool has fewer than 3 TMDB keywords. For those titles it reduces to genres plus director, and many titles would then share nearly the same vector. The overview gives them something to match on.

### 3. No LLM-written title profiles

The eval tested 40–60-word LLM profiles (themes, tone, mood, setting, pacing) as the embedded text, alone and combined with metadata. Profiles on their own did worse on every measure:

| | metadata | profiles alone |
| --- | ---: | ---: |
| Hit@5 vs TMDB recommendations | 0.52–0.65 | 0.47–0.49 |
| Manual review (out of 5) | 3.6–3.7 | 3.4 |

Profiles found better "feels like" matches for some titles (Severance next to Dollhouse and Rabbit Hole rather than The Office). For others they drifted off-genre (Green Room next to (500) Days of Summer).

Profile plus metadata scored a little higher in the manual review (3.88 against 3.67). It was level on TMDB recommendations and slightly lower on prompts. That review wasn't blind, so the edge is uncertain.

The gain doesn't justify what profiles cost:

- Some user's LLM key would have to write a profile for every title in the shared cache.
- Users with no LLM key would have titles without profiles in the same vector space. Searching profile vectors with metadata vectors kept only about 35–40% of the same neighbours.
- Profile vectors shift when the wording changes. Rewriting a title's profile with a second Gemini model kept only 46–52% of its top-5 neighbours.

Profile plus metadata stays recorded as a possible later upgrade. Adopting it would mean re-embedding the cache.

### 4. Keys and pauses

Embeddings need no API key. This settles ADR 0008 §8:

- The key gate for a preset prompt and for Regenerate is TMDB plus the user's LLM key. The LLM key is needed only because compile (#23) and the agent (#8) use it.
- A baseline refill needs only the TMDB key. It keeps running while the LLM key is missing, paused or over budget.
- Nothing in embedding spends LLM tokens or calls an LLM, during a refill or at any other time.

## Alternatives considered

- **Keep `gemini-embedding-001`.** Every user would need a Google key even if they use another LLM. Refills would pause when that key fails. Free-tier quotas can't embed a growing cache, and user prompts would go to Google. The quota also stopped the eval from measuring Gemini, so how much quality it would add is unknown.
- **Each user's own provider embeds.** Vectors from different models can't be compared. That would mean one vector per title per model, a separate cold cache for each model, and a scorer tuned for each.
- **`granite-embedding-english-r2` (Apache 2.0).** It has the same footprint and is clearly weaker at matching prompts. It's the fallback if the Gemma terms are unacceptable.
- **`granite-embedding-small-english-r2`** (55 MB in int8, 9 ms per title). It's the cheapest option and the weakest at matching prompts.
- **Metadata without the overview, or the #4 text with the name.** These were rejected in §2.
- **LLM-written profiles, alone or with metadata.** These were rejected in §3.

## Consequences

- The implementation (#41) replaces `GeminiEmbedder` and `embedder_for_user` with a local embedder, repoints `EMBEDDING_MODEL` at the local model, and removes the Gemini key requirement from embedding. It changes `embedding_text` to the text in §2 and clears the existing Gemini vectors so they are re-embedded lazily. Vectors from the two models must never be mixed in the column.
- Each worker process that embeds holds about 1.3 GB while the model is loaded. Large `WORKER_REPLICAS` counts need either memory to match, or a model that is loaded lazily and only in processes that embed.
- The first embed on a fresh install downloads about 1.26 GB.
- The baseline (#7) and ADR 0008's pause rules no longer depend on an embedding provider.
- The scorer weights tuned in #11 are tied to this model and text. Changing either means re-embedding and re-checking the weights, using `evals/embedding_eval/` as the harness.
