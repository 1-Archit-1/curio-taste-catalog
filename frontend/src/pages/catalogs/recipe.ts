/** Pure helpers for showing and hand-editing a recipe ("How Curio read your prompt"). */
import type { components } from "../../api/schema";

export type Recipe = components["schemas"]["Recipe"];
export type HardConstraints = components["schemas"]["HardConstraints"];
export type SoftPreferences = components["schemas"]["SoftPreferences"];
export type TmdbEntity = components["schemas"]["TmdbEntity"];
export type TitleRef = components["schemas"]["TitleRef"];
export type SeedTitle = components["schemas"]["SeedTitle"];
export type MediaType = "movie" | "series";
export type PromptType = Recipe["prompt_type"];

/** A recipe with every optional part filled in, so edits can spread it safely. */
export interface FullRecipe extends Recipe {
  seeds: SeedTitle[];
  hard: {
    required_genres: TmdbEntity[];
    excluded_genres: TmdbEntity[];
    required_keywords: TmdbEntity[];
    excluded_keywords: TmdbEntity[];
    year_from: number | null;
    year_to: number | null;
    original_language: string | null;
    runtime_min: number | null;
    runtime_max: number | null;
    min_vote_count: number | null;
    max_popularity: number | null;
  };
  soft: {
    keywords: TmdbEntity[];
    genres: TmdbEntity[];
    people: TmdbEntity[];
    mood_text: string | null;
  };
  warnings: NonNullable<Recipe["warnings"]>;
}

export function fullRecipe(recipe: Recipe): FullRecipe {
  const hard = recipe.hard ?? {};
  const soft = recipe.soft ?? {};
  return {
    ...recipe,
    seeds: recipe.seeds ?? [],
    hard: {
      required_genres: hard.required_genres ?? [],
      excluded_genres: hard.excluded_genres ?? [],
      required_keywords: hard.required_keywords ?? [],
      excluded_keywords: hard.excluded_keywords ?? [],
      year_from: hard.year_from ?? null,
      year_to: hard.year_to ?? null,
      original_language: hard.original_language ?? null,
      runtime_min: hard.runtime_min ?? null,
      runtime_max: hard.runtime_max ?? null,
      min_vote_count: hard.min_vote_count ?? null,
      max_popularity: hard.max_popularity ?? null,
    },
    soft: {
      keywords: soft.keywords ?? [],
      genres: soft.genres ?? [],
      people: soft.people ?? [],
      mood_text: soft.mood_text ?? null,
    },
    warnings: recipe.warnings ?? [],
  };
}

// TMDB's genre lists (`/genre/movie/list`, `/genre/tv/list`). Short and stable, so they live
// here: the API process can't call TMDB (ADR 0002). Names match `GENRE_NAMES` in
// `services/recipe_compile.py`.
export const GENRES: Record<MediaType, readonly TmdbEntity[]> = {
  movie: [
    { id: 28, name: "Action" },
    { id: 12, name: "Adventure" },
    { id: 16, name: "Animation" },
    { id: 35, name: "Comedy" },
    { id: 80, name: "Crime" },
    { id: 99, name: "Documentary" },
    { id: 18, name: "Drama" },
    { id: 10751, name: "Family" },
    { id: 14, name: "Fantasy" },
    { id: 36, name: "History" },
    { id: 27, name: "Horror" },
    { id: 10402, name: "Music" },
    { id: 9648, name: "Mystery" },
    { id: 10749, name: "Romance" },
    { id: 878, name: "Science Fiction" },
    { id: 10770, name: "TV Movie" },
    { id: 53, name: "Thriller" },
    { id: 10752, name: "War" },
    { id: 37, name: "Western" },
  ],
  series: [
    { id: 10759, name: "Action & Adventure" },
    { id: 16, name: "Animation" },
    { id: 35, name: "Comedy" },
    { id: 80, name: "Crime" },
    { id: 99, name: "Documentary" },
    { id: 18, name: "Drama" },
    { id: 10751, name: "Family" },
    { id: 10762, name: "Kids" },
    { id: 9648, name: "Mystery" },
    { id: 10763, name: "News" },
    { id: 10764, name: "Reality" },
    { id: 10765, name: "Sci-Fi & Fantasy" },
    { id: 10766, name: "Soap" },
    { id: 10767, name: "Talk" },
    { id: 10768, name: "War & Politics" },
    { id: 37, name: "Western" },
  ],
};

/** ISO 639-1 codes offered in the language dropdown, as TMDB uses them. */
export const LANGUAGES = [
  "en",
  "ko",
  "ja",
  "zh",
  "cn",
  "hi",
  "fr",
  "es",
  "it",
  "de",
  "pt",
  "ru",
  "sv",
  "da",
  "no",
  "pl",
  "tr",
  "fa",
  "th",
  "ta",
  "te",
  "ml",
] as const;

const displayNames =
  typeof Intl !== "undefined" && "DisplayNames" in Intl
    ? new Intl.DisplayNames(["en"], { type: "language" })
    : null;

export function languageName(code: string): string {
  // TMDB uses "cn" for Cantonese, which isn't an ISO 639-1 code.
  if (code === "cn") return "Cantonese";
  try {
    return displayNames?.of(code) ?? code;
  } catch {
    return code;
  }
}

export type PopularityLevel = "any" | "lesser_known" | "obscure" | "custom";

// The compile's mapping (`POPULARITY_LIMITS` in `services/recipe_compile.py`):
// (max TMDB popularity, min vote count).
const POPULARITY_LIMITS: Record<"lesser_known" | "obscure", [number, number]> =
  {
    lesser_known: [15, 50],
    obscure: [5, 20],
  };

export const POPULARITY_LABELS: Record<PopularityLevel, string> = {
  any: "Any",
  lesser_known: "Lesser known",
  obscure: "Obscure",
  custom: "Custom",
};

export function popularityLevel(
  hard: Pick<FullRecipe["hard"], "max_popularity" | "min_vote_count">,
): PopularityLevel {
  const { max_popularity: max, min_vote_count: votes } = hard;
  if (max === null && votes === null) return "any";
  for (const level of ["lesser_known", "obscure"] as const) {
    const [levelMax, levelVotes] = POPULARITY_LIMITS[level];
    if (max === levelMax && votes === levelVotes) return level;
  }
  return "custom";
}

export function popularityLimits(
  level: Exclude<PopularityLevel, "custom">,
): Pick<FullRecipe["hard"], "max_popularity" | "min_vote_count"> {
  if (level === "any") return { max_popularity: null, min_vote_count: null };
  const [max, votes] = POPULARITY_LIMITS[level];
  return { max_popularity: max, min_vote_count: votes };
}

export const PROMPT_TYPE_LABELS: Record<PromptType, string> = {
  like_title: "Like a title",
  topic: "A topic",
  mood: "A mood",
  taste_led: "Follows your taste",
  mixed: "Mixed",
};

export function formatRange(
  from: number | null,
  to: number | null,
  unit = "",
): string | null {
  const u = unit ? ` ${unit}` : "";
  if (from !== null && to !== null) {
    return from === to ? `${from}${u}` : `${from}–${to}${u}`;
  }
  if (from !== null) return `from ${from}${u}`;
  if (to !== null) return `up to ${to}${u}`;
  return null;
}

export function formatRuntime(
  min: number | null,
  max: number | null,
): string | null {
  if (min !== null && max !== null) return `${min}–${max} min`;
  if (max !== null) return `under ${max + 1} min`;
  if (min !== null) return `over ${min - 1} min`;
  return null;
}

export function posterUrl(path: string | null | undefined): string | null {
  return path ? `https://image.tmdb.org/t/p/w185${path}` : null;
}

export function titleLabel(title: TitleRef): string {
  return title.year ? `${title.name} (${title.year})` : title.name;
}

export type EntityList =
  | "required_genres"
  | "excluded_genres"
  | "required_keywords"
  | "excluded_keywords"
  | "soft_genres"
  | "soft_keywords"
  | "soft_people";

export function withoutEntity(
  recipe: FullRecipe,
  list: EntityList,
  id: number,
): FullRecipe {
  const drop = (items: TmdbEntity[]) => items.filter((e) => e.id !== id);
  switch (list) {
    case "soft_genres":
      return {
        ...recipe,
        soft: { ...recipe.soft, genres: drop(recipe.soft.genres) },
      };
    case "soft_keywords":
      return {
        ...recipe,
        soft: { ...recipe.soft, keywords: drop(recipe.soft.keywords) },
      };
    case "soft_people":
      return {
        ...recipe,
        soft: { ...recipe.soft, people: drop(recipe.soft.people) },
      };
    default:
      return {
        ...recipe,
        hard: { ...recipe.hard, [list]: drop(recipe.hard[list]) },
      };
  }
}

export function withoutSeed(recipe: FullRecipe, index: number): FullRecipe {
  return { ...recipe, seeds: recipe.seeds.filter((_, i) => i !== index) };
}

/** Make `alternative` the seed's match; the old match takes its place among the alternatives. */
export function withSwappedSeed(
  recipe: FullRecipe,
  index: number,
  alternative: TitleRef,
): FullRecipe {
  return {
    ...recipe,
    seeds: recipe.seeds.map((seed, i) =>
      i !== index
        ? seed
        : {
            ...seed,
            match: alternative,
            alternatives: (seed.alternatives ?? []).map((alt) =>
              alt.tmdb_id === alternative.tmdb_id &&
              alt.media_type === alternative.media_type
                ? seed.match
                : alt,
            ),
          },
    ),
  };
}

export type GenreChoice = "none" | "only" | "prefer" | "never";

export function genreChoice(recipe: FullRecipe, id: number): GenreChoice {
  if (recipe.hard.required_genres.some((g) => g.id === id)) return "only";
  if (recipe.hard.excluded_genres.some((g) => g.id === id)) return "never";
  if (recipe.soft.genres.some((g) => g.id === id)) return "prefer";
  return "none";
}

export function withGenreChoice(
  recipe: FullRecipe,
  genre: TmdbEntity,
  choice: GenreChoice,
): FullRecipe {
  const drop = (items: TmdbEntity[]) => items.filter((g) => g.id !== genre.id);
  const add = (items: TmdbEntity[], when: GenreChoice) =>
    choice === when ? [...drop(items), genre] : drop(items);
  return {
    ...recipe,
    hard: {
      ...recipe.hard,
      required_genres: add(recipe.hard.required_genres, "only"),
      excluded_genres: add(recipe.hard.excluded_genres, "never"),
    },
    soft: { ...recipe.soft, genres: add(recipe.soft.genres, "prefer") },
  };
}
