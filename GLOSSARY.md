# Curio

Curio is a self-hosted Stremio/Nuvio addon that serves each user catalogs of movie and series recommendations built from their own taste. These are the words to use for its concepts in docs, issues, UI text and conversation.

## Taste

**Source**:
A typed input to a user's taste: a Simkl connection, a Letterboxd diary feed, or a Letterboxd export.
_Avoid_: Feed (unless it is one), integration

**Role**:
What a source means for one user: My history, Inspiration or Pick list.

**My history**:
The role of a source that records the user's own watching and ratings.
_Avoid_: Self (in UI text)

**Inspiration**:
The role of someone else's source (usually a friend's) whose high ratings count as signal for the user's taste.
_Avoid_: Taste source, friend source

**Pick list**:
The role of a source whose titles can be recommended directly in a catalog preset.
_Avoid_: Candidates, candidate source, pool

**Watch history**:
A user's titles merged from all their My history sources, using the priority order they set.
_Avoid_: Library, diary

**Veto**:
A user's mark on a title, either "Seen" or "Not for me", that keeps it out of their catalogs.

**Exclusion**:
A title that is never recommended to a user: watched, dropped or vetoed.

**Anti-taste**:
Titles that count against similar titles: low ratings, dropped series and "Not for me" vetoes.
_Avoid_: Dislikes, negative history

## Catalogs

**Catalog slot**:
One of the six catalogs Curio declares in its addon manifest (three for movies, three for series), which Stremio, Nuvio and other addon apps show as a row of titles. A user fills each slot by choosing which of their catalog presets it shows.
_Avoid_: Row, position, Nuvio position, shelf

**Catalog preset**:
A user's saved definition of what a catalog slot shows: a media type, a name and a prompt. "Preset" for short.
_Avoid_: Row, row definition

**Preset titles**:
The ranked titles stored for a catalog preset, which are what its catalog slot serves. They belong to the preset, not the slot.
_Avoid_: Candidates, row titles, results

**Rank**:
A title's place among its preset titles.
_Avoid_: Position

**Recipe**:
The structured form of a preset's prompt: its prompt type, seed titles, hard constraints and soft preferences. Shown to users as "How Curio read your prompt".
_Avoid_: Query, plan

**Prompt type**:
The kind of request a prompt makes: like a title, a topic, a mood, taste-led or mixed.

**Seed title**:
A title named in a prompt as a reference point ("like Bodies Bodies Bodies").

**Hard constraint**:
A rule in a recipe that every preset title must pass, such as a year range, language or excluded genre.
_Avoid_: Filter (for the recipe part)

**Soft preference**:
A part of a recipe that only affects ranking, such as preferred keywords or the mood text.

**Mood text**:
The short "feel" part of a recipe, matched against title embeddings. Shown to users as "Feel".
_Avoid_: Vibe, description

**Exhausted**:
The state of a preset whose last run found too few titles it hadn't shown before. Automatic refills and scheduled refreshes wait, longer after each such run, until a run finds enough, the recipe changes, or the user's history changes a lot (a new Letterboxd import or a full Simkl sync). Shown to users as "Out of new titles".

**Refresh schedule**:
How often a preset in a catalog slot regenerates on its own: weekly (the default), daily, or off. Shown to users as "Refresh".
_Avoid_: Cron, refresh interval

**Active user**:
A user whose catalogs were requested by an addon app, or who used the web app, in the last 14 days. Scheduled work runs only for active users.

## Generation

**Pool**:
The titles gathered for a preset before filtering, scoring and picking.
_Avoid_: Candidates, candidate pool

**Embedding**:
A 768-number vector per title, or per mood text, that places similar ones near each other.
_Avoid_: Vector (alone), profile

**Baseline**:
The way of generating preset titles that calls no chat LLM and needs only a TMDB key.

**Agent**:
The way of generating preset titles that uses the user's LLM to search further than the baseline.

**Match options**:
The TMDB titles offered when a title from an export didn't match one confidently.
_Avoid_: Candidates, suggestions
