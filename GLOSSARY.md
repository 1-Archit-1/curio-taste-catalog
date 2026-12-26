# Curio

Curio is a self-hosted Stremio/Nuvio addon that serves each user rows of movie and series recommendations built from their own taste. These are the words to use for its concepts in docs, issues, UI text and conversation.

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
The role of a source whose titles can be recommended directly in a row.
_Avoid_: Candidates, candidate source, pool

**Watch history**:
A user's titles merged from all their My history sources, using the priority order they set.
_Avoid_: Library, diary

**Veto**:
A user's mark on a title, either "Seen" or "Not for me", that keeps it out of their rows.

**Exclusion**:
A title that is never recommended to a user: watched, dropped or vetoed.

**Anti-taste**:
Titles that count against similar titles: low ratings, dropped series and "Not for me" vetoes.
_Avoid_: Dislikes, negative history

## Rows

**Row**:
A user's definition of one recommendation row: a media type, a name and a prompt.
_Avoid_: Preset (in UI text and docs), catalog

**Position in Nuvio**:
One of six fixed places (three for movies, three for series) where a user's rows appear in Stremio or Nuvio, each showing one row.
_Avoid_: Slot (in UI text and docs)

**Row titles**:
The titles stored for a row, which are what Nuvio shows.
_Avoid_: Candidates, results

**Recipe**:
The structured form of a row's prompt: its prompt type, seed titles, hard constraints and soft preferences. Shown to users as "How Curio read your prompt".
_Avoid_: Query, plan

**Prompt type**:
The kind of request a prompt makes: like a title, a topic, a mood, taste-led or mixed.

**Seed title**:
A title named in a prompt as a reference point ("like Bodies Bodies Bodies").

**Hard constraint**:
A rule in a recipe that every row title must pass, such as a year range, language or excluded genre.
_Avoid_: Filter (for the recipe part)

**Soft preference**:
A part of a recipe that only affects ranking, such as preferred keywords or the mood text.

**Mood text**:
The short "feel" part of a recipe, matched against title embeddings. Shown to users as "Feel".
_Avoid_: Vibe, description

**Exhausted**:
The state of a row whose refills stopped finding new titles. Shown to users as "Out of new titles".

## Generation

**Pool**:
The titles gathered for a row before filtering, scoring and picking.
_Avoid_: Candidates, candidate pool

**Embedding**:
A 768-number vector per title, or per mood text, that places similar ones near each other.
_Avoid_: Vector (alone), profile

**Baseline**:
The way of generating row titles that calls no chat LLM and needs only a TMDB key.

**Agent**:
The way of generating row titles that uses the user's LLM to search further than the baseline.

**Match options**:
The TMDB titles offered when a title from an export didn't match one confidently.
_Avoid_: Candidates, suggestions
