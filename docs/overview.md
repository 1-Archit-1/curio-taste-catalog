# How Curio works

This is the plain-language tour. Words in bold are defined in [`GLOSSARY.md`](../GLOSSARY.md). For the engineering reference (processes, layers, the job queue, migrations), see [`architecture.md`](architecture.md). For why things are the way they are, see the ADRs in [`adr/`](adr/).

Each step below is marked **Built**, **Next** (decided, with an issue open) or **Planned** (later milestones).

## What Curio does

Curio is a self-hosted addon for Stremio and Nuvio. It learns what you like from your watch history and serves up to six catalogs of recommendations, three for movies and three for series, shown as rows inside the app you already use. You decide what each catalog is about by writing a short prompt such as "melancholic road thrillers", "shows which are christmas themed" or "something I'd love". Several people can share one Curio server, and each gets their own catalogs.

Each user brings their own keys: a TMDB key (required) and, optionally, an LLM key (Gemini, OpenAI, Anthropic or OpenRouter). Keys are stored encrypted, and only background workers can read them ([ADR 0002](adr/0002-per-user-api-keys.md)).

## The journey of a recommendation

### 1. Curio learns your taste (Built)

You connect **taste sources** in the Taste Sources tab:

- **Simkl**, through OAuth. Curio syncs your library, ratings and statuses (watched, watching, dropped, plan to watch): when you connect or press Sync now, when you open your catalogs or Curio (at most every 6 hours), and once a day while you use Curio.
- **A Letterboxd diary RSS feed.** It's public and polled every few hours.
- **A Letterboxd export ZIP** (ratings, diary, lists). It's matched to TMDB titles in a background job.

Each source has a **role**:

- **My history** sources are your own watching and ratings.
- **Inspiration** sources are someone else's (a friend's feed) whose high ratings count as signal.
- **Pick list** sources are lists whose titles can be recommended directly.

Curio merges your My history sources into one **watch history**. When two sources disagree about a title, the priority order you set on the Sources page decides ([ADR 0009](adr/0009-source-ownership-and-history-provenance.md)).

From that history Curio derives two things:

- **Exclusions:** titles you've watched or dropped, plus titles you vetoed as "seen" or "not for me". These are never recommended.
- **Anti-taste:** titles you rated 5/10 or lower, series you dropped, and "not for me" vetoes. They count against similar titles.

Titles are identified by their TMDB ID ([ADR 0007](adr/0007-titles-keyed-by-tmdb.md)). Title details (genres, keywords, director, overview, ratings) are fetched from TMDB once and cached for everyone.

### 2. You set up catalog presets (Built; prompts Next)

A **catalog preset** ("preset" for short) is a media type (movie or series), a name and a prompt. You choose which preset each of the six fixed **catalog slots** shows (`Curio Movies 1–3`, `Curio Series 1–3`). Stremio, Nuvio and other addon apps show each slot as a row.

Today a preset's prompt is stored but not yet used. The prompt box and recipe editing arrive in [#24](https://github.com/1-Archit-1/curio-taste-catalog/issues/24).

### 3. The prompt becomes a recipe (Next: [#23](https://github.com/1-Archit-1/curio-taste-catalog/issues/23), [ADR 0008](adr/0008-preset-prompts-compile-to-recipes.md))

When you save a prompt, a background job asks your LLM, once, to turn it into a **recipe**. A recipe is a structured description of what the preset's titles should contain:

- **Prompt type:** `like_title`, `topic`, `mood`, `taste_led` or `mixed`.
- **Seed titles,** resolved to TMDB IDs ("like Bodies Bodies Bodies").
- **Hard constraints,** which every title must pass: years, language, runtime, required or excluded genres and keywords, vote count, popularity ceiling.
- **Soft preferences,** which only affect ranking: preferred keywords, genres and people, and a short **mood text**.

For example, "90s Korean thrillers under 100 minutes, no horror" becomes:

| | |
| --- | --- |
| Hard constraints | years 1990–1999, language `ko`, runtime ≤ 100, exclude Horror |
| Mood text | "Korean thrillers" |

Anything exact or negated goes into constraints. Only the "feel" goes into mood text, because that's the part embeddings are good at.

You can see the recipe (shown as "How Curio read your prompt") and fix it by hand. A blank prompt needs no LLM: it gets a ready-made `taste_led` recipe that follows your taste alone. Compiling is the only step of regular generation that spends LLM tokens.

### 4. A pool is gathered (Built: [#7](https://github.com/1-Archit-1/curio-taste-catalog/issues/7))

A background job builds a **pool** of possible titles from several sources:

- **Recipe queries:** TMDB recommendations and "similar" titles for the seeds, and TMDB discover queries using the recipe's keywords, genres and filters.
- **Taste-seeded recommendations:** TMDB recommendations for your own top-rated titles.
- **Pick lists:** a linked Pick list source.
- **Inspiration:** titles your Inspiration sources (usually friends) rated 8/10 or higher.

The prompt type decides how much of the pool each source supplies. A source with nothing to offer, such as a preset with no Pick list, gives its share to the others.

### 5. Filter, embed, score, pick (Built: [#41](https://github.com/1-Archit-1/curio-taste-catalog/issues/41), [#7](https://github.com/1-Archit-1/curio-taste-catalog/issues/7))

1. **Filter.** Every title in the pool must pass the recipe's hard constraints, whichever source found it, and must not be excluded. If too few pass, the preset gets fewer titles rather than padded with off-prompt titles.
2. **Embed.** Each title gets a vector, a list of 768 numbers that places similar titles near each other. It's computed from the title's genres, keywords, director and overview by a small model that runs on the worker's CPU (`embeddinggemma-300m`). It needs no API key, and each title is embedded once for everyone ([ADR 0011](adr/0011-local-embedding-model.md)). The worker downloads the model (about 1.26 GB) the first time it embeds, and keeps it in a shared volume.
3. **Score.** The same scorer is used everywhere ([ADR 0008](adr/0008-preset-prompts-compile-to-recipes.md) §5). It combines:
   - **Prompt match:** how close the title's vector is to the mood text's vector and to the seeds.
   - **Taste similarity:** closeness to your nearest favourites, minus closeness to your anti-taste titles.
   - **Rating confidence:** a high rating backed by many votes.
   - **A popularity adjustment:** a strong penalty for "hidden gems" prompts, none for topic prompts.

   The prompt type decides how much each part counts.
4. **Pick.** The top 50 become the **preset titles**, chosen with a diversity pass, so a catalog isn't one franchise or one director.

The filters decide what's allowed, TMDB decides what's considered, and the mood text helps decide the order. TMDB can't search by vector, so the embedding ranks the pool and doesn't find titles itself. Searching Curio's own cache by vector is planned for later.

This **baseline** pipeline calls no chat LLM, so it needs only your TMDB key. It also refills presets in a catalog slot automatically when they run low (fewer than half the titles the last run saved are left), for example after you watch or veto titles, and refreshes them on their **Refresh** schedule (weekly by default, or daily, or off). Scheduled work stops for accounts that haven't opened their catalogs or Curio in 14 days, and starts again when they do. If a run stops finding new titles, the preset is marked **exhausted** (shown as "Out of new titles") and automatic refills and refreshes wait a day before trying again, then longer each time, up to 30 days. A run that finds new titles, a change to the prompt, a new Letterboxd import or a full Simkl sync ends the wait.

### 6. Your app shows the catalogs (Built)

You add Curio to Stremio or Nuvio with a private addon URL that contains a random token. Nuvio can't log in, so the token identifies you. You can revoke it.

When the app asks for a catalog, Curio reads the stored preset titles for the preset in that slot, drops anything now excluded, and returns them page by page. No generation or LLM call happens at request time. Curio only serves titles that have an IMDb ID, since that's how the apps identify titles, and it records which titles it served.

### 7. Later: the agent and taste memory (Planned: [#8](https://github.com/1-Archit-1/curio-taste-catalog/issues/8)–[#11](https://github.com/1-Archit-1/curio-taste-catalog/issues/11))

- **An LLM agent (#8, #9)** will run Regenerate for users with an LLM key. It starts from the recipe, uses tools (TMDB search, discover, taste similarity) to dig further, and is scored by the same scorer. Its reasoning will be visible in an Agent Traces tab.
- **Taste memory (#10)** is a short written summary of your taste, per media type, that the agent reads and you can edit.
- **Live evals (#11)** compare the agent against the baseline, and tune the scorer's weights.

## Where things run and what they need

| Step | Runs in | Needs |
| --- | --- | --- |
| Adding a source, uploading an export | API (request) | nothing, or a TMDB key for ZIP matching (done in a worker) |
| Syncing Simkl, importing a ZIP, polling RSS | worker | Simkl connection, TMDB key for ZIP matching, nothing for RSS |
| Compiling a prompt into a recipe | worker | TMDB + LLM key |
| Baseline generation and refills | worker | TMDB key only |
| Agent generation | worker | TMDB + LLM key |
| Serving catalogs to Nuvio | API (request) | nothing, since it reads stored titles |

Background work runs as **jobs** in a Postgres-backed queue, and their progress streams live to the browser. Without a key, a job waits paused and resumes when you add the key. See [`architecture.md`](architecture.md#background-jobs) for how that works.

## Words used in this document

See [`GLOSSARY.md`](../GLOSSARY.md).
