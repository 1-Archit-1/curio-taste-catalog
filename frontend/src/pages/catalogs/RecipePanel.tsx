import { useEffect, useState } from "react";
import { apiClient, extractErrorDetail } from "../../api/client";
import type { components } from "../../api/schema";
import { Chip } from "../../components/Chip";
import { useJobEvents } from "../../hooks/useJobEvents";
import { RecipeEditor } from "./RecipeEditor";
import styles from "./RecipePanel.module.css";
import {
  type EntityList,
  type FullRecipe,
  formatRange,
  formatRuntime,
  fullRecipe,
  languageName,
  POPULARITY_LABELS,
  PROMPT_TYPE_LABELS,
  popularityLevel,
  posterUrl,
  type TitleRef,
  titleLabel,
  withoutEntity,
  withoutSeed,
  withSwappedSeed,
} from "./recipe";

type PresetOut = components["schemas"]["PresetOut"];
type JobOut = components["schemas"]["JobOut"];

const ACTIVE = new Set(["queued", "running"]);

export interface RecipePanelProps {
  preset: PresetOut;
  /** Why compiling is locked by keys, or `null`. */
  promptBlocked: string | null;
  onPresetChange: (preset: PresetOut) => void;
  /** Reload the preset from the API (after a compile finishes). */
  onRefresh: () => Promise<void> | void;
}

export function RecipePanel({
  preset,
  promptBlocked,
  onPresetChange,
  onRefresh,
}: RecipePanelProps) {
  const [compileJob, setCompileJob] = useState<JobOut | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editorOpen, setEditorOpen] = useState(false);
  const [openSeed, setOpenSeed] = useState<number | null>(null);

  const compiling = preset.recipe_status === "compiling";

  // Find the compile job to follow whenever the preset says it is compiling.
  useEffect(() => {
    setError(null);
    setOpenSeed(null);
    if (!compiling) {
      setCompileJob(null);
      return;
    }
    let cancelled = false;
    void (async () => {
      const { data, response } = await apiClient.GET(
        "/api/presets/{preset_id}/jobs/latest",
        {
          params: {
            path: { preset_id: preset.id },
            query: { job_kind: "compile" },
          },
        },
      );
      if (!cancelled && response.ok && data) setCompileJob(data.job ?? null);
    })();
    return () => {
      cancelled = true;
    };
  }, [preset.id, compiling]);

  const jobActive = compileJob !== null && ACTIVE.has(compileJob.status);

  useJobEvents({
    jobId: jobActive ? compileJob.id : null,
    onTerminal: (job) => {
      setCompileJob(job);
      void onRefresh();
    },
    onError: (message) => setError(message),
  });

  async function saveRecipe(next: FullRecipe): Promise<boolean> {
    setSaving(true);
    setError(null);
    try {
      const {
        data,
        error: apiError,
        response,
      } = await apiClient.PUT("/api/presets/{preset_id}/recipe", {
        params: { path: { preset_id: preset.id } },
        body: next,
      });
      if (response.ok && data) {
        onPresetChange(data);
        return true;
      }
      if (response.status !== 401) {
        setError(extractErrorDetail(apiError, "Could not save the change."));
      }
      return false;
    } finally {
      setSaving(false);
    }
  }

  async function handleCompile() {
    setSaving(true);
    setError(null);
    try {
      const {
        data,
        error: apiError,
        response,
      } = await apiClient.POST("/api/presets/{preset_id}/compile", {
        params: { path: { preset_id: preset.id } },
      });
      if (response.ok && data) {
        onPresetChange(data.preset);
      } else if (response.status !== 401) {
        setError(extractErrorDetail(apiError, "Could not read the prompt."));
      }
    } finally {
      setSaving(false);
    }
  }

  const hasPrompt = Boolean(preset.prompt);
  const pausedJob = compileJob?.status === "paused" ? compileJob : null;

  const statusBadge = compiling ? (
    <span className="badge badge-active">Reading your prompt</span>
  ) : preset.recipe_status === "failed" ? (
    <span className="badge badge-err">Failed</span>
  ) : preset.recipe ? (
    <span className="badge badge-ok">Ready</span>
  ) : (
    <span className="badge badge-warn">Not read yet</span>
  );

  return (
    <section
      className={styles.panel}
      aria-label="How Curio read your prompt"
      aria-busy={compiling || saving}
    >
      <header className={styles.header}>
        <div className={styles.heading}>
          <h3>How Curio read your prompt</h3>
          {statusBadge}
          {preset.recipe_edited && (
            <span className="badge">Edited by hand</span>
          )}
        </div>
        <div className="row">
          {preset.recipe && (
            <button
              type="button"
              className="btn small"
              disabled={saving}
              onClick={() => setEditorOpen(true)}
            >
              Edit rules
            </button>
          )}
          {hasPrompt && (
            <button
              type="button"
              className="btn small"
              disabled={saving || compiling || promptBlocked !== null}
              title={promptBlocked ?? undefined}
              onClick={() => void handleCompile()}
            >
              {preset.recipe ? "Re-read prompt" : "Read prompt"}
            </button>
          )}
        </div>
      </header>

      <p className={styles.note}>
        The rules Curio's LLM took from your prompt. Fix them here, or edit the
        prompt and Curio reads it again.
      </p>
      {preset.recipe_status === "failed" && preset.recipe_error && (
        <p className={styles.failed} role="alert">
          Couldn't read the prompt: {preset.recipe_error}
          {preset.recipe ? " Showing the last version that worked." : ""}
        </p>
      )}
      {pausedJob?.paused_reason && (
        <p className={styles.failed} role="alert">
          Reading paused: {pausedJob.paused_reason}
        </p>
      )}
      {hasPrompt && promptBlocked && (
        <p className={styles.note}>{promptBlocked}</p>
      )}
      {preset.recipe_edited && hasPrompt && (
        <p className={styles.note}>
          Your edits stay until the prompt is read again.
        </p>
      )}
      {error && <p className="status err">{error}</p>}

      {preset.recipe ? (
        <RecipeLines
          recipe={fullRecipe(preset.recipe)}
          disabled={saving || compiling}
          openSeed={openSeed}
          onToggleSeed={(i) => setOpenSeed((prev) => (prev === i ? null : i))}
          onChange={(next) => {
            setOpenSeed(null);
            void saveRecipe(next);
          }}
        />
      ) : (
        <p className={styles.note}>
          {compiling
            ? "Curio is reading your prompt. This takes a few seconds."
            : "Curio hasn't read this prompt yet. Use Read prompt to see how it understands it."}
        </p>
      )}

      {preset.recipe && editorOpen && (
        <RecipeEditor
          mediaType={preset.media_type}
          recipe={fullRecipe(preset.recipe)}
          onClose={() => setEditorOpen(false)}
          onSave={async (next) => {
            if (await saveRecipe(next)) setEditorOpen(false);
          }}
          saving={saving}
          error={error}
        />
      )}
    </section>
  );
}

interface RecipeLinesProps {
  recipe: FullRecipe;
  disabled: boolean;
  openSeed: number | null;
  onToggleSeed: (index: number) => void;
  onChange: (recipe: FullRecipe) => void;
}

function RecipeLines({
  recipe,
  disabled,
  openSeed,
  onToggleSeed,
  onChange,
}: RecipeLinesProps) {
  const { hard, soft } = recipe;
  const remove = (list: EntityList, id: number) => () =>
    onChange(withoutEntity(recipe, list, id));
  const clearHard = (patch: Partial<FullRecipe["hard"]>) => () =>
    onChange({ ...recipe, hard: { ...recipe.hard, ...patch } });

  const years = formatRange(hard.year_from, hard.year_to);
  const runtime = formatRuntime(hard.runtime_min, hard.runtime_max);
  const popularity = popularityLevel(hard);

  const only = [
    ...hard.required_genres.map((g) => (
      <Chip
        key={`g${g.id}`}
        label={g.name}
        tone="only"
        disabled={disabled}
        onRemove={remove("required_genres", g.id)}
      />
    )),
    years && (
      <Chip
        key="years"
        label={years}
        tone="only"
        disabled={disabled}
        onRemove={clearHard({ year_from: null, year_to: null })}
      />
    ),
    hard.original_language && (
      <Chip
        key="lang"
        label={languageName(hard.original_language)}
        tone="only"
        disabled={disabled}
        onRemove={clearHard({ original_language: null })}
      />
    ),
    runtime && (
      <Chip
        key="runtime"
        label={runtime}
        tone="only"
        disabled={disabled}
        onRemove={clearHard({ runtime_min: null, runtime_max: null })}
      />
    ),
    popularity !== "any" && (
      <Chip
        key="pop"
        label={POPULARITY_LABELS[popularity]}
        tone="only"
        disabled={disabled}
        onRemove={clearHard({ max_popularity: null, min_vote_count: null })}
      />
    ),
  ].filter(Boolean);

  const never = [
    ...hard.excluded_genres.map((g) => (
      <Chip
        key={`g${g.id}`}
        label={g.name}
        tone="never"
        disabled={disabled}
        onRemove={remove("excluded_genres", g.id)}
      />
    )),
    ...hard.excluded_keywords.map((k) => (
      <Chip
        key={`k${k.id}`}
        label={k.name}
        tone="never"
        disabled={disabled}
        onRemove={remove("excluded_keywords", k.id)}
      />
    )),
  ];

  const leaning = [
    ...soft.genres.map((g) => (
      <Chip
        key={`g${g.id}`}
        label={g.name}
        tone="prefer"
        disabled={disabled}
        onRemove={remove("soft_genres", g.id)}
      />
    )),
    ...soft.keywords.map((k) => (
      <Chip
        key={`k${k.id}`}
        label={k.name}
        tone="prefer"
        disabled={disabled}
        onRemove={remove("soft_keywords", k.id)}
      />
    )),
    ...soft.people.map((p) => (
      <Chip
        key={`p${p.id}`}
        label={p.name}
        tone="prefer"
        disabled={disabled}
        onRemove={remove("soft_people", p.id)}
      />
    )),
  ];

  const nothingElse =
    recipe.seeds.length === 0 &&
    only.length === 0 &&
    hard.required_keywords.length === 0 &&
    never.length === 0 &&
    leaning.length === 0 &&
    !soft.mood_text;

  return (
    <dl className={styles.lines}>
      <dt>Type</dt>
      <dd>
        {PROMPT_TYPE_LABELS[recipe.prompt_type]}
        {nothingElse && recipe.prompt_type === "taste_led" && (
          <span className="muted">
            {" "}
            · titles are picked from your taste alone
          </span>
        )}
      </dd>

      {recipe.seeds.length > 0 && (
        <>
          <dt>Like</dt>
          <dd className={styles.seeds}>
            {recipe.seeds.map((seed, i) => (
              <SeedCard
                key={`${seed.match.media_type}:${seed.match.tmdb_id}`}
                title={seed.match}
                alternatives={seed.alternatives ?? []}
                open={openSeed === i}
                disabled={disabled}
                onToggle={() => onToggleSeed(i)}
                onSwap={(alt) => onChange(withSwappedSeed(recipe, i, alt))}
                onRemove={() => onChange(withoutSeed(recipe, i))}
              />
            ))}
          </dd>
        </>
      )}

      {only.length > 0 && (
        <>
          <dt>Only</dt>
          <dd className={styles.chips}>{only}</dd>
        </>
      )}

      {hard.required_keywords.length > 0 && (
        <>
          <dt>About</dt>
          <dd className={styles.chips}>
            {hard.required_keywords.map((k) => (
              <Chip
                key={k.id}
                label={k.name}
                tone="only"
                disabled={disabled}
                onRemove={remove("required_keywords", k.id)}
              />
            ))}
            {hard.required_keywords.length > 1 && (
              <span className="muted">(any one of these)</span>
            )}
          </dd>
        </>
      )}

      {never.length > 0 && (
        <>
          <dt>Never</dt>
          <dd className={styles.chips}>{never}</dd>
        </>
      )}

      {leaning.length > 0 && (
        <>
          <dt>Leaning</dt>
          <dd className={styles.chips}>{leaning}</dd>
        </>
      )}

      {soft.mood_text && (
        <>
          <dt>Feel</dt>
          <dd className={styles.feel}>“{soft.mood_text}”</dd>
        </>
      )}

      {recipe.warnings.length > 0 && (
        <>
          <dt className="muted">Couldn't find</dt>
          <dd className={`${styles.chips} muted`}>
            {recipe.warnings.map((w) => `“${w.name}”`).join(", ")} (skipped)
          </dd>
        </>
      )}
    </dl>
  );
}

interface SeedCardProps {
  title: TitleRef;
  alternatives: TitleRef[];
  open: boolean;
  disabled: boolean;
  onToggle: () => void;
  onSwap: (alternative: TitleRef) => void;
  onRemove: () => void;
}

function SeedCard({
  title,
  alternatives,
  open,
  disabled,
  onToggle,
  onSwap,
  onRemove,
}: SeedCardProps) {
  const poster = posterUrl(title.poster_path);
  return (
    <div className={styles.seed}>
      <div className={styles.seedMain}>
        {poster ? (
          <img className={styles.seedPoster} src={poster} alt="" />
        ) : (
          <div className={styles.seedPoster} aria-hidden="true" />
        )}
        <div className={styles.seedText}>
          <span className={styles.seedName}>{titleLabel(title)}</span>
          <div className="row">
            {alternatives.length > 0 && (
              <button
                type="button"
                className="btn small ghost"
                aria-expanded={open}
                disabled={disabled}
                onClick={onToggle}
              >
                Not this one?
              </button>
            )}
            <button
              type="button"
              className="btn small ghost"
              aria-label={`Remove ${title.name}`}
              disabled={disabled}
              onClick={onRemove}
            >
              Remove
            </button>
          </div>
        </div>
      </div>
      {open && (
        <ul className={styles.alternatives} aria-label="Other matches">
          {alternatives.map((alt) => {
            const altPoster = posterUrl(alt.poster_path);
            return (
              <li key={`${alt.media_type}:${alt.tmdb_id}`}>
                <button
                  type="button"
                  className={styles.alternative}
                  disabled={disabled}
                  onClick={() => onSwap(alt)}
                >
                  {altPoster ? (
                    <img src={altPoster} alt="" />
                  ) : (
                    <span className={styles.altBlank} aria-hidden="true" />
                  )}
                  <span>Use {titleLabel(alt)}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
