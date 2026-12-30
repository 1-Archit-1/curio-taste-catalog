import { type FormEvent, useId, useState } from "react";
import { Link } from "react-router";
import { apiClient, extractErrorDetail } from "../../api/client";
import type { components } from "../../api/schema";
import { Modal } from "../../components/Modal";
import styles from "./PresetForm.module.css";

type PresetOut = components["schemas"]["PresetOut"];
type SourceOut = components["schemas"]["SourceOut"];
type MediaType = PresetOut["media_type"];
type RefreshSchedule = NonNullable<PresetOut["refresh_schedule"]>;

const PROMPT_MAX = 300;

const PROMPT_EXAMPLES: Record<MediaType, string> = {
  movie: "e.g. 90s Korean thrillers under two hours, nothing too gory",
  series: "e.g. Slow-burn mysteries like Mare of Easttown",
};

const REFRESH_OPTIONS: { value: RefreshSchedule; label: string }[] = [
  { value: "weekly", label: "Weekly" },
  { value: "daily", label: "Daily" },
  { value: "off", label: "Off" },
];

function parseOptionalRating(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

export interface PresetFormProps {
  /** The preset to edit; omit to create one. */
  preset?: PresetOut;
  /** Why the prompt box is locked by keys, or `null`. */
  promptBlocked: string | null;
  /** The user's Pick list sources, offered as "Pick from". */
  pickLists: SourceOut[];
  onClose: () => void;
  onSaved: (preset: PresetOut) => void;
}

/** Create or edit a catalog preset, in a modal that is open while mounted. */
export function PresetForm({
  preset,
  promptBlocked,
  pickLists,
  onClose,
  onSaved,
}: PresetFormProps) {
  const editing = preset !== undefined;
  const [name, setName] = useState(preset?.name ?? "");
  const [mediaType, setMediaType] = useState<MediaType>(
    preset?.media_type ?? "movie",
  );
  const [minRating, setMinRating] = useState(
    preset?.min_rating != null ? String(preset.min_rating) : "",
  );
  const [prompt, setPrompt] = useState(preset?.prompt ?? "");
  const [pickListId, setPickListId] = useState(
    preset?.pick_list_source_id ?? "",
  );
  const [refreshSchedule, setRefreshSchedule] = useState<RefreshSchedule>(
    preset?.refresh_schedule ?? "weekly",
  );
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [confirmDiscard, setConfirmDiscard] = useState(false);

  const trimmedPrompt = prompt.trim();
  const promptChanged = trimmedPrompt !== (preset?.prompt ?? "");

  async function save(discardRecipeEdits: boolean) {
    const trimmedName = name.trim();
    if (!trimmedName) {
      setError("Give the preset a name.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const pickList = pickListId || null;
      const result = editing
        ? await apiClient.PATCH("/api/presets/{preset_id}", {
            params: { path: { preset_id: preset.id } },
            body: {
              name: trimmedName,
              min_rating: parseOptionalRating(minRating),
              // Only send what changed: a new prompt starts a compile.
              ...(promptChanged ? { prompt: trimmedPrompt || null } : {}),
              ...(pickList !== (preset.pick_list_source_id ?? null)
                ? { pick_list_source_id: pickList }
                : {}),
              ...(refreshSchedule !== preset.refresh_schedule
                ? { refresh_schedule: refreshSchedule }
                : {}),
              discard_recipe_edits: discardRecipeEdits,
            },
          })
        : await apiClient.POST("/api/presets", {
            body: {
              name: trimmedName,
              media_type: mediaType,
              min_rating: parseOptionalRating(minRating),
              prompt: trimmedPrompt || null,
              pick_list_source_id: pickList,
              refresh_schedule: refreshSchedule,
            },
          });
      if (result.response.ok && result.data) {
        onSaved(result.data);
      } else if (result.response.status !== 401) {
        setError(
          extractErrorDetail(
            result.error,
            editing
              ? "Could not save the preset."
              : "Could not create the preset.",
          ),
        );
      }
    } finally {
      setSaving(false);
    }
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (editing && preset.recipe_edited && promptChanged) {
      setConfirmDiscard(true);
      return;
    }
    void save(false);
  }

  const formId = "preset-form";
  const promptId = useId();
  const pickListFieldId = useId();
  const refreshFieldId = useId();
  const runsWithFieldId = useId();

  return (
    <>
      <Modal
        title={editing ? `Edit ${preset.name}` : "New catalog preset"}
        open
        onClose={onClose}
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
              {saving ? "Saving..." : editing ? "Save" : "Create preset"}
            </button>
          </>
        }
      >
        <form id={formId} className={styles.form} onSubmit={handleSubmit}>
          <label className="field">
            <span>Name</span>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Late Night Thrillers"
              // biome-ignore lint/a11y/noAutofocus: the first field of a dialog the user opened
              autoFocus
            />
          </label>

          <div className={styles.pair}>
            <label className="field">
              <span>Media type</span>
              <select
                value={mediaType}
                disabled={editing}
                onChange={(e) => setMediaType(e.target.value as MediaType)}
              >
                <option value="movie">Movies</option>
                <option value="series">Series</option>
              </select>
            </label>
            <label className="field">
              <span>Minimum rating (optional)</span>
              <input
                type="number"
                min="0"
                max="10"
                step="0.1"
                value={minRating}
                onChange={(e) => setMinRating(e.target.value)}
                placeholder="e.g. 7.0"
              />
            </label>
          </div>

          <div className="field">
            <label htmlFor={promptId}>Prompt (optional)</label>
            <textarea
              id={promptId}
              rows={3}
              maxLength={PROMPT_MAX}
              value={prompt}
              disabled={promptBlocked !== null}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder={PROMPT_EXAMPLES[mediaType]}
            />
            <span className={styles.promptFoot}>
              <span>
                {promptBlocked ? (
                  <>
                    {promptBlocked} <Link to="/settings">Open Settings</Link>
                    {prompt && (
                      // A blank prompt needs no LLM, so clearing one stays possible.
                      <>
                        {" · "}
                        <button
                          type="button"
                          className={styles.linkButton}
                          onClick={() => setPrompt("")}
                        >
                          Clear prompt
                        </button>
                      </>
                    )}
                  </>
                ) : (
                  "Leave it blank to follow your taste alone."
                )}
              </span>
              <span className={styles.counter}>
                {prompt.length}/{PROMPT_MAX}
              </span>
            </span>
          </div>

          <div className="field">
            <label htmlFor={pickListFieldId}>Pick from (optional)</label>
            <select
              id={pickListFieldId}
              value={pickListId}
              disabled={pickLists.length === 0 && !pickListId}
              onChange={(e) => setPickListId(e.target.value)}
            >
              <option value="">No Pick list</option>
              {pickLists.map((source) => (
                <option key={source.id} value={source.id}>
                  {source.label}
                </option>
              ))}
            </select>
            <span className={styles.hint}>
              {pickLists.length === 0 ? (
                <>
                  Add a source with the Pick list role on{" "}
                  <Link to="/sources">Taste Sources</Link> to recommend titles
                  straight from it.
                </>
              ) : (
                "Some of this preset's titles can come straight from this list, if they fit the prompt."
              )}
            </span>
          </div>

          <div className={styles.pair}>
            <div className="field">
              <label htmlFor={refreshFieldId}>Refresh</label>
              <select
                id={refreshFieldId}
                value={refreshSchedule}
                onChange={(e) =>
                  setRefreshSchedule(e.target.value as RefreshSchedule)
                }
              >
                {REFRESH_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
              <span className={styles.hint}>
                Only presets in a catalog slot refresh on their own.
              </span>
            </div>
            <div className="field">
              <label htmlFor={runsWithFieldId}>
                Automatic runs use{" "}
                <span className="badge badge-accent">Coming soon</span>
              </label>
              {/* A placeholder until the agent exists (#56): nothing is saved. */}
              <select id={runsWithFieldId} value="baseline" disabled>
                <option value="baseline">Baseline</option>
                <option value="agent">Agent</option>
              </select>
              <span className={styles.hint}>
                The agent will be able to run scheduled and low-pool refreshes.
              </span>
            </div>
          </div>
          {error && (
            <p className="status err" role="alert">
              {error}
            </p>
          )}
        </form>
      </Modal>

      <Modal
        title="Replace your edits?"
        open={confirmDiscard}
        size="small"
        onClose={() => setConfirmDiscard(false)}
        footer={
          <>
            <button
              className="btn"
              type="button"
              onClick={() => setConfirmDiscard(false)}
            >
              Keep editing
            </button>
            <button
              className="btn primary"
              type="button"
              onClick={() => {
                setConfirmDiscard(false);
                void save(true);
              }}
            >
              Change prompt
            </button>
          </>
        }
      >
        <p className={styles.confirm}>
          You edited how Curio reads this prompt by hand. A new prompt is read
          from scratch, so those edits will be replaced.
        </p>
      </Modal>
    </>
  );
}
