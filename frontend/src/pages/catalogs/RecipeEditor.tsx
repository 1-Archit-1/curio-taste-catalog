import { type FormEvent, useId, useState } from "react";
import { Modal } from "../../components/Modal";
import styles from "./RecipeEditor.module.css";
import {
  type FullRecipe,
  GENRES,
  type GenreChoice,
  genreChoice,
  LANGUAGES,
  languageName,
  type MediaType,
  type PopularityLevel,
  popularityLevel,
  popularityLimits,
  withGenreChoice,
} from "./recipe";

const MOOD_MAX = 200;

const GENRE_CHOICES: { value: GenreChoice; label: string }[] = [
  { value: "only", label: "Only" },
  { value: "prefer", label: "Prefer" },
  { value: "never", label: "Never" },
];

function toNumber(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  return Number.isFinite(n) ? Math.round(n) : null;
}

function toText(value: number | null): string {
  return value === null ? "" : String(value);
}

export interface RecipeEditorProps {
  mediaType: MediaType;
  recipe: FullRecipe;
  saving: boolean;
  error: string | null;
  onClose: () => void;
  onSave: (recipe: FullRecipe) => void | Promise<void>;
}

/**
 * Edit a recipe's rules by hand, in a modal that is open while mounted. Names can't be looked
 * up here (ADR 0002), so keywords, people and seed titles are only removed in the panel, and
 * genres come from TMDB's fixed list.
 */
export function RecipeEditor({
  mediaType,
  recipe,
  saving,
  error,
  onClose,
  onSave,
}: RecipeEditorProps) {
  // Mounted only while open, so each opening starts from the saved recipe.
  const [draft, setDraft] = useState(recipe);
  const [yearFrom, setYearFrom] = useState(toText(recipe.hard.year_from));
  const [yearTo, setYearTo] = useState(toText(recipe.hard.year_to));
  const [runtimeMin, setRuntimeMin] = useState(toText(recipe.hard.runtime_min));
  const [runtimeMax, setRuntimeMax] = useState(toText(recipe.hard.runtime_max));
  const [feel, setFeel] = useState(recipe.soft.mood_text ?? "");
  const [localError, setLocalError] = useState<string | null>(null);

  const popularity = popularityLevel(draft.hard);
  const language = draft.hard.original_language;

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    const hard = {
      ...draft.hard,
      year_from: toNumber(yearFrom),
      year_to: toNumber(yearTo),
      runtime_min: toNumber(runtimeMin),
      runtime_max: toNumber(runtimeMax),
    };
    if (
      hard.year_from !== null &&
      hard.year_to !== null &&
      hard.year_from > hard.year_to
    ) {
      setLocalError("The first year must not be after the last.");
      return;
    }
    if (
      hard.runtime_min !== null &&
      hard.runtime_max !== null &&
      hard.runtime_min > hard.runtime_max
    ) {
      setLocalError("The shortest runtime must not be above the longest.");
      return;
    }
    setLocalError(null);
    void onSave({
      ...draft,
      hard,
      soft: { ...draft.soft, mood_text: feel.trim() || null },
    });
  }

  const formId = "recipe-editor-form";
  const feelId = useId();

  return (
    <Modal
      title="Edit how Curio reads this prompt"
      open
      onClose={onClose}
      size="large"
      footer={
        <>
          <button className="btn" type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn primary"
            type="submit"
            form={formId}
            disabled={saving}
          >
            {saving ? "Saving..." : "Save changes"}
          </button>
        </>
      }
    >
      <form id={formId} className={styles.form} onSubmit={handleSubmit}>
        <p className="subtitle">
          Changes here are kept until you recompile the prompt. To add a title,
          keyword or person, edit the prompt instead.
        </p>

        <div className={styles.grid}>
          <fieldset>
            <legend>Years</legend>
            <div className={styles.pair}>
              <input
                type="number"
                aria-label="From year"
                placeholder="From"
                min={1870}
                max={2100}
                value={yearFrom}
                onChange={(e) => setYearFrom(e.target.value)}
              />
              <span className="muted">to</span>
              <input
                type="number"
                aria-label="To year"
                placeholder="To"
                min={1870}
                max={2100}
                value={yearTo}
                onChange={(e) => setYearTo(e.target.value)}
              />
            </div>
          </fieldset>

          <fieldset>
            <legend>Runtime (minutes)</legend>
            <div className={styles.pair}>
              <input
                type="number"
                aria-label="Shortest runtime"
                placeholder="Min"
                min={1}
                max={1000}
                value={runtimeMin}
                onChange={(e) => setRuntimeMin(e.target.value)}
              />
              <span className="muted">to</span>
              <input
                type="number"
                aria-label="Longest runtime"
                placeholder="Max"
                min={1}
                max={1000}
                value={runtimeMax}
                onChange={(e) => setRuntimeMax(e.target.value)}
              />
            </div>
          </fieldset>

          <label className="field">
            <span>Original language</span>
            <select
              value={language ?? ""}
              onChange={(e) =>
                setDraft((d) => ({
                  ...d,
                  hard: {
                    ...d.hard,
                    original_language: e.target.value || null,
                  },
                }))
              }
            >
              <option value="">Any language</option>
              {language &&
                !(LANGUAGES as readonly string[]).includes(language) && (
                  <option value={language}>{languageName(language)}</option>
                )}
              {LANGUAGES.map((code) => (
                <option key={code} value={code}>
                  {languageName(code)}
                </option>
              ))}
            </select>
          </label>

          <label className="field">
            <span>Popularity</span>
            <select
              value={popularity}
              onChange={(e) => {
                const level = e.target.value as PopularityLevel;
                if (level === "custom") return;
                setDraft((d) => ({
                  ...d,
                  hard: { ...d.hard, ...popularityLimits(level) },
                }));
              }}
            >
              <option value="any">Any</option>
              <option value="lesser_known">Lesser known</option>
              <option value="obscure">Obscure</option>
              {popularity === "custom" && (
                <option value="custom" disabled>
                  Custom
                </option>
              )}
            </select>
          </label>
        </div>

        <div className="field">
          <label htmlFor={feelId}>Feel</label>
          <textarea
            id={feelId}
            rows={2}
            maxLength={MOOD_MAX}
            placeholder="e.g. melancholic road thrillers"
            value={feel}
            onChange={(e) => setFeel(e.target.value)}
          />
          <span className={styles.hint}>
            The mood Curio matches titles against. Keep years, lengths and “no
            …” out of it: those belong in the rules above.
          </span>
        </div>

        <fieldset className={styles.genres}>
          <legend>Genres</legend>
          <div className={styles.genreGrid}>
            {GENRES[mediaType].map((genre) => {
              const choice = genreChoice(draft, genre.id);
              return (
                <div key={genre.id} className={styles.genreRow}>
                  <span className={styles.genreName}>{genre.name}</span>
                  <div className={styles.segmented}>
                    {GENRE_CHOICES.map(({ value, label }) => (
                      <button
                        key={value}
                        type="button"
                        aria-label={`${genre.name}: ${label}`}
                        aria-pressed={choice === value}
                        className={`${styles.segment} ${choice === value ? styles[value] : ""}`}
                        onClick={() =>
                          setDraft((d) =>
                            withGenreChoice(
                              d,
                              genre,
                              choice === value ? "none" : value,
                            ),
                          )
                        }
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        </fieldset>

        {(localError || error) && (
          <p className="status err" role="alert">
            {localError || error}
          </p>
        )}
      </form>
    </Modal>
  );
}
