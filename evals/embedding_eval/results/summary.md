# Embedding eval summary (#20)

## How to read this

Each table has one row per embedding model and one column per embedded-text variant (a = genres/keywords/director, b = production text with overview, c = LLM profile, d = profile + genres, e = a + overview without title name or year). TMDB recommendations are a noisy proxy for taste similarity: they reflect co-viewing and popularity, so even a good model scores well below 1. The prompt judgments come from an LLM (`gemini-3.5-flash-lite`) that sees only TMDB facts (name, year, genres, keywords, overview, language, runtime), never the profile. Prompts are embedded and judged as their soft `query_text`; hard filters narrow the candidate pool for every model and variant, as the SQL filters do in production. Use differences between rows and columns, not absolute values. n/a means the vectors or grades for that cell do not exist.

Pool: 1717 titles, 73 anchors, 11 judged prompts (549 graded titles). Reports: [neighbours.md](neighbours.md), [prompts.md](prompts.md), [timings.md](timings.md).

## Prompts

| id | media | type | text | query_text | filters |
|---|---|---|---|---|---|
| road | movie | mood | melancholic road thrillers |  |  |
| bodies | movie | like_title | movies like Bodies Bodies Bodies |  |  |
| korean90s | movie | mixed | 90s Korean thrillers under 100 minutes | Korean thrillers | {"original_language": "ko"} |
| villeneuve | movie | mixed | Villeneuve-style sci-fi |  |  |
| hidden | movie | taste_led | hidden gems, no horror | hidden gems | {"exclude_genres": ["Horror"]} |
| cozy | movie | mood | cozy feel-good comedies |  |  |
| heist | movie | topic | heist movies with a clever twist |  |  |
| love | movie | taste_led | something I'd love |  |  |
| christmas | tv | topic | shows which are christmas themed |  |  |
| mindbend | tv | mood | slow-burn mind-bending sci-fi series |  |  |
| workplace | tv | topic | workplace comedies |  |  |
| political | tv | mood | dark political dramas |  |  |

## Title to title (against TMDB recommendations)

### hit@5 (all anchors)

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.625 | 0.452 | 0.414 | 0.463 | 0.627 | n/a |
| granite-small-r2 | 0.627 | 0.540 | 0.444 | 0.474 | 0.688 | n/a |
| embeddinggemma-300m | 0.647 | 0.523 | 0.466 | 0.493 | 0.641 | 0.644 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

### recall@10 (all anchors)

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.560 | 0.395 | 0.378 | 0.385 | 0.541 | n/a |
| granite-small-r2 | 0.597 | 0.434 | 0.358 | 0.399 | 0.592 | n/a |
| embeddinggemma-300m | 0.578 | 0.445 | 0.388 | 0.427 | 0.566 | 0.538 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

### hit@5, movies / series

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.632 / 0.614 | 0.459 / 0.441 | 0.355 / 0.503 | 0.405 / 0.552 | 0.618 / 0.641 | n/a |
| granite-small-r2 | 0.641 / 0.607 | 0.536 / 0.545 | 0.409 / 0.497 | 0.455 / 0.503 | 0.705 / 0.662 | n/a |
| embeddinggemma-300m | 0.627 / 0.676 | 0.477 / 0.593 | 0.441 / 0.503 | 0.468 / 0.531 | 0.623 / 0.669 | 0.591 / 0.724 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

Random baseline: hit@5 0.024 (movies 0.019, series 0.031), recall@10 0.024.

## Prompt to title (LLM-judged)

### nDCG@10 (macro over prompts)

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.654 | 0.559 | 0.640 | 0.654 | 0.665 | n/a |
| granite-small-r2 | 0.616 | 0.569 | 0.619 | 0.635 | 0.675 | n/a |
| embeddinggemma-300m | 0.767 | 0.774 | 0.732 | 0.727 | 0.762 | 0.756 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

### precision@10 (grade >= 1)

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.727 | 0.655 | 0.764 | 0.782 | 0.764 | n/a |
| granite-small-r2 | 0.727 | 0.655 | 0.718 | 0.736 | 0.764 | n/a |
| embeddinggemma-300m | 0.891 | 0.864 | 0.836 | 0.827 | 0.855 | 0.864 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

### strict precision@10 (grade = 2)

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.518 | 0.391 | 0.455 | 0.455 | 0.473 | n/a |
| granite-small-r2 | 0.445 | 0.400 | 0.436 | 0.445 | 0.473 | n/a |
| embeddinggemma-300m | 0.600 | 0.591 | 0.573 | 0.582 | 0.564 | 0.582 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

### nDCG@10 by prompt type

#### like_title (1 prompts)

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.286 | 0.415 | 0.280 | 0.275 | 0.413 | n/a |
| granite-small-r2 | 0.095 | 0.464 | 0.256 | 0.314 | 0.428 | n/a |
| embeddinggemma-300m | 0.576 | 0.709 | 0.391 | 0.381 | 0.685 | 0.483 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

#### mixed (2 prompts)

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.903 | 0.698 | 0.616 | 0.642 | 0.770 | n/a |
| granite-small-r2 | 0.877 | 0.630 | 0.599 | 0.611 | 0.841 | n/a |
| embeddinggemma-300m | 0.922 | 0.802 | 0.740 | 0.706 | 0.854 | 0.877 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

#### mood (4 prompts)

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.596 | 0.448 | 0.606 | 0.648 | 0.657 | n/a |
| granite-small-r2 | 0.553 | 0.476 | 0.621 | 0.647 | 0.602 | n/a |
| embeddinggemma-300m | 0.733 | 0.769 | 0.759 | 0.765 | 0.753 | 0.708 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

#### taste_led (1 prompts)

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.079 | 0.196 | 0.420 | 0.340 | 0.126 | n/a |
| granite-small-r2 | 0.270 | 0.172 | 0.301 | 0.353 | 0.354 | n/a |
| embeddinggemma-300m | 0.398 | 0.376 | 0.368 | 0.339 | 0.247 | 0.424 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

#### topic (3 prompts)

| model | a soup | b soup_overview | c profile | d profile_genres | e soup_overview | f profile_soup |
|---|---|---|---|---|---|---|
| granite-r2 | 0.879 | 0.782 | 0.894 | 0.901 | 0.870 | n/a |
| granite-small-r2 | 0.816 | 0.820 | 0.857 | 0.838 | 0.850 | n/a |
| embeddinggemma-300m | 0.895 | 0.916 | 0.924 | 0.936 | 0.911 | 0.940 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

## Mixed space (titles without a profile among profile-embedded titles)

Anchors embedded with the first variant, searched against the pool embedded with the second. overlap@5 is the share of top-5 neighbours shared with the same-variant search of the second variant.

| model | a→d hit@5 | a→d overlap@5 | b→d hit@5 | b→d overlap@5 | b→c hit@5 | b→c overlap@5 |
|---|---|---|---|---|---|---|
| granite-r2 | 0.523 | 0.373 | 0.460 | 0.326 | 0.471 | 0.310 |
| granite-small-r2 | 0.564 | 0.337 | 0.482 | 0.318 | 0.403 | 0.266 |
| embeddinggemma-300m | 0.575 | 0.384 | 0.564 | 0.395 | 0.542 | 0.351 |
| gemini-embedding-001 | n/a | n/a | n/a | n/a | n/a | n/a |

## Profile-writer swap

Anchors embedded from profiles written by the alt model (`gemini-3.1-flash-lite`) instead of `gemini-3.5-flash-lite`, searched against the main pool.

| model / variant | overlap@5 with main | hit@5 (alt) | hit@5 (main) | mean cosine |
|---|---|---|---|---|
| granite-r2 / c | 0.381 | 0.400 | 0.414 | 0.910 |
| granite-r2 / d | 0.408 | 0.438 | 0.463 | 0.918 |
| granite-r2 / f | n/a | n/a | n/a | n/a |
| granite-small-r2 / c | 0.356 | 0.362 | 0.444 | 0.908 |
| granite-small-r2 / d | 0.427 | 0.468 | 0.474 | 0.926 |
| granite-small-r2 / f | n/a | n/a | n/a | n/a |
| embeddinggemma-300m / c | 0.455 | 0.386 | 0.466 | 0.827 |
| embeddinggemma-300m / d | 0.515 | 0.471 | 0.493 | 0.858 |
| embeddinggemma-300m / f | 0.729 | 0.638 | 0.644 | 0.945 |
| gemini-embedding-001 / c | n/a | n/a | n/a | n/a |
| gemini-embedding-001 / d | n/a | n/a | n/a | n/a |
| gemini-embedding-001 / f | n/a | n/a | n/a | n/a |

## Embedding wall time

Seconds to embed the 1717-title pool (`query` is the 12 prompts, `*_alt` the 73 anchors). Gemini times include network waits and quota back-off.

| model | query | a_soup | b_soup_overview | c_profile | d_profile_genres | e_soup_overview | f_profile_soup | c_profile_alt | d_profile_genres_alt | f_profile_soup_alt |
|---|---|---|---|---|---|---|---|---|---|---|
| granite-r2 | 0.1 | 43.6 | 109.3 | 62.1 | 60.1 | 112.3 | n/a | 2.2 | 2.6 | n/a |
| granite-small-r2 | 0.0 | 18.9 | 42.5 | 14.4 | 16.8 | 30.1 | n/a | 0.6 | 0.7 | n/a |
| embeddinggemma-300m | 0.1 | 62.4 | 115.2 | 81.5 | 92.0 | 95.1 | 120.6 | 2.0 | 2.3 | 5.2 |
| gemini-embedding-001 | 0.4 | n/a | n/a | n/a | n/a | n/a | n/a | n/a | n/a | n/a |
