import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router";
import { apiClient, extractErrorDetail } from "../api/client";
import type { components } from "../api/schema";
import { Modal } from "../components/Modal";
import { useJobEvents } from "../hooks/useJobEvents";
import { keyGate } from "../lib/keyGate";
import styles from "./CatalogsPage.module.css";
import { PresetForm } from "./catalogs/PresetForm";
import { PresetTitles } from "./catalogs/PresetTitles";
import { RecipePanel } from "./catalogs/RecipePanel";

type SlotOut = components["schemas"]["SlotOut"];
type PresetOut = components["schemas"]["PresetOut"];
type JobOut = components["schemas"]["JobOut"];
type RunEventOut = components["schemas"]["RunEventOut"];
type SettingsResponse = components["schemas"]["SettingsResponse"];
type SourceOut = components["schemas"]["SourceOut"];

interface StatusMessage {
  text: string;
  kind: "" | "ok" | "err";
}

const NO_STATUS: StatusMessage = { text: "", kind: "" };

const MEDIA_LABELS: Record<PresetOut["media_type"], string> = {
  movie: "Movies",
  series: "Series",
};

const REFRESH_LABELS: Record<PresetOut["refresh_schedule"], string> = {
  weekly: "Weekly",
  daily: "Daily",
  off: "Off",
};

/** "new" opens the create form; a preset ID opens its edit form. */
type FormTarget = "new" | string | null;

function recipeBadge(preset: PresetOut) {
  if (preset.recipe_status === "compiling") {
    return <span className="badge badge-active">Reading prompt</span>;
  }
  if (preset.recipe_status === "failed") {
    return <span className="badge badge-err">Prompt failed</span>;
  }
  if (!preset.recipe) {
    return <span className="badge badge-warn">Prompt not read</span>;
  }
  if (preset.exhausted) {
    return <span className="badge badge-warn">Out of new titles</span>;
  }
  return null;
}

function exhaustedNotice(preset: PresetOut): string {
  const until = preset.exhausted_until
    ? new Date(preset.exhausted_until).toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
      })
    : null;
  return (
    "Out of new titles. The last run found no titles this preset hadn't " +
    `shown before, so automatic refills wait${until ? ` until ${until}` : ""}. ` +
    "Regenerate still works, and changing the prompt starts afresh."
  );
}

function jobBadgeClass(status: string, active: boolean): string {
  if (status === "succeeded") return "badge badge-ok";
  if (status === "failed" || status === "paused") return "badge badge-err";
  return active ? "badge badge-active" : "badge";
}

export function CatalogsPage() {
  const [slots, setSlots] = useState<SlotOut[]>([]);
  const [presets, setPresets] = useState<PresetOut[]>([]);
  const [selectedPresetId, setSelectedPresetId] = useState<string | null>(null);
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [pickLists, setPickLists] = useState<SourceOut[]>([]);
  const [loaded, setLoaded] = useState(false);

  const [activeJob, setActiveJob] = useState<JobOut | null>(null);
  const [jobEvents, setJobEvents] = useState<RunEventOut[]>([]);
  const [submittingRegenerate, setSubmittingRegenerate] = useState(false);
  const [regenerateError, setRegenerateError] = useState<string | null>(null);
  const [titlesReloadKey, setTitlesReloadKey] = useState(0);

  const [loadError, setLoadError] = useState<string | null>(null);
  const [slotStatus, setSlotStatus] = useState<StatusMessage>(NO_STATUS);
  const [presetStatus, setPresetStatus] = useState<StatusMessage>(NO_STATUS);
  const [formTarget, setFormTarget] = useState<FormTarget>(null);
  const [deleteTarget, setDeleteTarget] = useState<PresetOut | null>(null);

  const refreshSettings = useCallback(async () => {
    const { data, response } = await apiClient.GET("/api/settings");
    if (response.ok && data) setSettings(data);
  }, []);

  const refreshPresets = useCallback(async () => {
    const { data, response } = await apiClient.GET("/api/presets");
    if (response.ok && data) setPresets(data.presets);
  }, []);

  const loadInitial = useCallback(async () => {
    const [slotsRes, presetsRes, settingsRes, sourcesRes] = await Promise.all([
      apiClient.GET("/api/slots"),
      apiClient.GET("/api/presets"),
      apiClient.GET("/api/settings"),
      apiClient.GET("/api/sources"),
    ]);

    if (!slotsRes.response.ok) {
      if (slotsRes.response.status !== 401) {
        setLoadError(
          extractErrorDetail(slotsRes.error, "Could not load catalog slots."),
        );
      }
      return;
    }
    if (!presetsRes.response.ok) {
      if (presetsRes.response.status !== 401) {
        setLoadError(
          extractErrorDetail(
            presetsRes.error,
            "Could not load catalog presets.",
          ),
        );
      }
      return;
    }
    if (settingsRes.response.ok && settingsRes.data) {
      setSettings(settingsRes.data);
    }
    if (sourcesRes.response.ok && sourcesRes.data) {
      setPickLists(
        sourcesRes.data.sources.filter((s) => s.role === "pick_list"),
      );
    }

    const loadedSlots = slotsRes.data?.slots ?? [];
    const loadedPresets = presetsRes.data?.presets ?? [];
    setSlots(loadedSlots);
    setPresets(loadedPresets);
    setLoadError(null);
    setLoaded(true);

    const firstAssigned = loadedSlots.find((s) => s.preset_id !== null);
    setSelectedPresetId(
      firstAssigned?.preset_id ?? loadedPresets[0]?.id ?? null,
    );
  }, []);

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  // Follow the selected preset's latest Regenerate.
  useEffect(() => {
    setActiveJob(null);
    setJobEvents([]);
    setRegenerateError(null);
    if (!selectedPresetId) return;
    let cancelled = false;
    void (async () => {
      const { data, response } = await apiClient.GET(
        "/api/presets/{preset_id}/jobs/latest",
        {
          params: {
            path: { preset_id: selectedPresetId },
            query: { job_kind: "regenerate" },
          },
        },
      );
      if (cancelled) return;
      if (response.ok && data) {
        setActiveJob(data.job ?? null);
        setJobEvents(data.events ?? []);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [selectedPresetId]);

  const isJobActive =
    activeJob?.status === "queued" || activeJob?.status === "running";

  useJobEvents({
    jobId: isJobActive ? (activeJob?.id ?? null) : null,
    onStep: (event) => {
      // Deduplicate by event ID in case the initial SSE replay overlaps with REST state.
      setJobEvents((prev) =>
        prev.some((ev) => ev.id === event.id) ? prev : [...prev, event],
      );
    },
    onTerminal: (job) => {
      setActiveJob(job);
      if (job.status === "succeeded") {
        setTitlesReloadKey((k) => k + 1);
        // Remaining titles and "Out of new titles" change with the new titles.
        void refreshPresets();
      } else if (job.status === "paused") {
        // Refresh settings so the paused-key notice appears at once.
        void refreshSettings();
      }
    },
    onError: (message) => setRegenerateError(message),
  });

  function replacePreset(updated: PresetOut) {
    setPresets((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
    setSlots((prev) =>
      prev.map((s) =>
        s.preset_id === updated.id ? { ...s, preset_name: updated.name } : s,
      ),
    );
  }

  async function handleRegenerate() {
    if (!selectedPresetId) return;
    setSubmittingRegenerate(true);
    setRegenerateError(null);
    try {
      const { data, error, response } = await apiClient.POST(
        "/api/presets/{preset_id}/regenerate",
        { params: { path: { preset_id: selectedPresetId } } },
      );
      if (response.ok && data) {
        setJobEvents([]);
        setActiveJob(data);
      } else if (response.status !== 401) {
        setRegenerateError(
          extractErrorDetail(error, "Could not start regeneration."),
        );
      }
    } finally {
      setSubmittingRegenerate(false);
    }
  }

  async function handleAssignSlot(slotId: string, presetId: string) {
    setSlotStatus(NO_STATUS);
    const { data, error, response } = await apiClient.PUT(
      "/api/slots/{slot_id}",
      {
        params: { path: { slot_id: slotId } },
        body: { preset_id: presetId || null },
      },
    );
    if (response.ok && data) {
      setSlots((prev) => prev.map((s) => (s.slot_id === slotId ? data : s)));
      setSlotStatus({ text: `Updated ${data.name}.`, kind: "ok" });
    } else if (response.status !== 401) {
      setSlotStatus({
        text: extractErrorDetail(error, "Could not update the catalog slot."),
        kind: "err",
      });
    }
  }

  async function handleDeletePreset(preset: PresetOut) {
    setPresetStatus(NO_STATUS);
    const { error, response } = await apiClient.DELETE(
      "/api/presets/{preset_id}",
      { params: { path: { preset_id: preset.id } } },
    );
    setDeleteTarget(null);
    if (response.ok) {
      const remaining = presets.filter((p) => p.id !== preset.id);
      setPresets(remaining);
      setSlots((prev) =>
        prev.map((s) =>
          s.preset_id === preset.id
            ? { ...s, preset_id: null, preset_name: null }
            : s,
        ),
      );
      if (selectedPresetId === preset.id) {
        setSelectedPresetId(remaining[0]?.id ?? null);
      }
      setPresetStatus({ text: `Deleted "${preset.name}".`, kind: "ok" });
    } else if (response.status !== 401) {
      setPresetStatus({
        text: extractErrorDetail(error, "Could not delete preset."),
        kind: "err",
      });
    }
  }

  const gate = keyGate(settings);
  const selectedPreset = presets.find((p) => p.id === selectedPresetId) ?? null;
  const editingPreset =
    formTarget && formTarget !== "new"
      ? (presets.find((p) => p.id === formTarget) ?? null)
      : null;

  const regenerateBlocked = !selectedPreset
    ? null
    : (gate.regenerateBlocked ??
      (selectedPreset.recipe
        ? null
        : selectedPreset.recipe_status === "compiling"
          ? "Curio is still reading this preset's prompt."
          : "Curio needs to read this preset's prompt first. Use Read prompt below."));

  const slotsFor = (presetId: string) =>
    slots.filter((s) => s.preset_id === presetId).map((s) => s.name);

  return (
    <div>
      {loadError && (
        <div className="notice notice-err" role="alert">
          {loadError}
        </div>
      )}

      <section className="card">
        <h2>Catalog slots</h2>
        <p className="subtitle">
          Your addon app (Stremio, Nuvio and others) shows six Curio catalogs.
          Choose which preset fills each one.
        </p>
        <div className={styles.slotColumns}>
          {(["movie", "series"] as const).map((mediaType) => (
            <div key={mediaType} className={styles.slotColumn}>
              <h3 className={styles.columnTitle}>{MEDIA_LABELS[mediaType]}</h3>
              {slots
                .filter((slot) => slot.media_type === mediaType)
                .map((slot) => (
                  <label
                    key={slot.slot_id}
                    className={styles.slotRow}
                    data-slot-id={slot.slot_id}
                  >
                    <span className={styles.slotName}>{slot.name}</span>
                    <select
                      aria-label={`Preset for ${slot.name}`}
                      className={slot.preset_id ? "" : styles.unassigned}
                      value={slot.preset_id ?? ""}
                      onChange={(e) =>
                        void handleAssignSlot(slot.slot_id, e.target.value)
                      }
                    >
                      <option value="">Unassigned</option>
                      {presets
                        .filter((p) => p.media_type === slot.media_type)
                        .map((preset) => (
                          <option key={preset.id} value={preset.id}>
                            {preset.name}
                          </option>
                        ))}
                    </select>
                  </label>
                ))}
            </div>
          ))}
        </div>
        {slotStatus.text && (
          <div className={`status ${slotStatus.kind}`}>{slotStatus.text}</div>
        )}
      </section>

      <section className="card">
        <div className={styles.cardHeader}>
          <div>
            <h2>Catalog presets</h2>
            <p className="subtitle">
              A preset describes what one catalog shows. Select one to see how
              Curio reads it and the titles it picked.
            </p>
          </div>
          <button
            className="btn primary"
            type="button"
            onClick={() => setFormTarget("new")}
          >
            New preset
          </button>
        </div>

        {loaded && presets.length === 0 ? (
          <div className={styles.emptyPresets}>
            <p>No presets yet.</p>
            <p className="muted">
              Create one with a prompt like “cozy autumn mysteries”, or leave
              the prompt blank to follow your taste.
            </p>
          </div>
        ) : (
          <ul className={styles.presetList}>
            {presets.map((preset) => {
              const isSelected = preset.id === selectedPresetId;
              const inSlots = slotsFor(preset.id);
              return (
                <li key={preset.id} data-preset-id={preset.id}>
                  <button
                    type="button"
                    className={
                      isSelected
                        ? `${styles.presetRow} ${styles.presetSelected}`
                        : styles.presetRow
                    }
                    aria-pressed={isSelected}
                    onClick={() => setSelectedPresetId(preset.id)}
                  >
                    <span className={styles.presetTop}>
                      <span className={styles.presetName}>{preset.name}</span>
                      <span className="badge">
                        {MEDIA_LABELS[preset.media_type]}
                      </span>
                      {recipeBadge(preset)}
                    </span>
                    <span className={styles.presetPrompt}>
                      {preset.prompt ?? "Follows your taste"}
                    </span>
                    <span className={styles.presetSlots}>
                      {inSlots.length > 0
                        ? `In ${inSlots.join(", ")}`
                        : "Not in a catalog slot"}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
        {presetStatus.text && (
          <div className={`status ${presetStatus.kind}`}>
            {presetStatus.text}
          </div>
        )}
      </section>

      {selectedPreset && (
        <section
          className="card"
          aria-label={`Preset ${selectedPreset.name}`}
          data-selected-preset={selectedPreset.id}
        >
          <div className={styles.detailHeader}>
            <div>
              <h2 className={styles.detailTitle}>{selectedPreset.name}</h2>
              <div className={styles.detailMeta}>
                <span className="badge">
                  {MEDIA_LABELS[selectedPreset.media_type]}
                </span>
                {selectedPreset.min_rating != null && (
                  <span className="muted">
                    Rated {selectedPreset.min_rating.toFixed(1)}+
                  </span>
                )}
                <span className="muted">
                  Refresh: {REFRESH_LABELS[selectedPreset.refresh_schedule]}
                </span>
                <span className="muted">Generation: Smart</span>
              </div>
            </div>
            <div className="row">
              <button
                className="btn"
                type="button"
                onClick={() => setFormTarget(selectedPreset.id)}
              >
                Edit
              </button>
              <button
                className="btn danger"
                type="button"
                onClick={() => setDeleteTarget(selectedPreset)}
              >
                Delete
              </button>
            </div>
          </div>

          <blockquote className={styles.prompt}>
            {selectedPreset.prompt ? (
              <>“{selectedPreset.prompt}”</>
            ) : (
              <span className="muted">
                No prompt. This preset follows your taste alone.
              </span>
            )}
          </blockquote>

          <RecipePanel
            preset={selectedPreset}
            promptBlocked={gate.promptBlocked}
            onPresetChange={replacePreset}
            onRefresh={refreshPresets}
          />

          <PresetTitles
            presetId={selectedPreset.id}
            remainingCount={selectedPreset.remaining_count}
            reloadKey={titlesReloadKey}
            onVetoChange={() => void refreshPresets()}
            action={
              <button
                className="btn primary"
                type="button"
                disabled={
                  regenerateBlocked !== null ||
                  isJobActive ||
                  submittingRegenerate
                }
                title={regenerateBlocked ?? undefined}
                onClick={() => void handleRegenerate()}
              >
                {isJobActive ? "Regenerating..." : "Regenerate titles"}
              </button>
            }
          >
            {regenerateBlocked && (
              <div className="notice" role="status">
                {regenerateBlocked}{" "}
                {gate.regenerateBlocked && (
                  <Link to="/settings">Open Settings</Link>
                )}
              </div>
            )}

            {selectedPreset.exhausted && (
              <div className="notice" role="status">
                {exhaustedNotice(selectedPreset)}
              </div>
            )}

            {regenerateError && (
              <div className="status err">{regenerateError}</div>
            )}

            {activeJob && (
              <section
                className={styles.jobBox}
                aria-label="Regeneration status"
              >
                <div className={styles.jobHeader}>
                  <span className={styles.jobTitle}>Latest run</span>
                  <span
                    className={jobBadgeClass(activeJob.status, isJobActive)}
                  >
                    {activeJob.status}
                  </span>
                </div>
                {(activeJob.paused_reason || activeJob.last_error) && (
                  <p className={styles.jobError}>
                    {activeJob.paused_reason || activeJob.last_error}
                  </p>
                )}
                {jobEvents.length > 0 && (
                  <ul className={styles.eventList}>
                    {jobEvents.map((ev) => (
                      <li key={ev.id} className={styles.eventItem}>
                        <span className={styles.eventStep}>{ev.step}</span>
                        <span>{ev.message}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            )}
          </PresetTitles>
        </section>
      )}

      {formTarget !== null && (formTarget === "new" || editingPreset) && (
        <PresetForm
          preset={editingPreset ?? undefined}
          promptBlocked={gate.promptBlocked}
          pickLists={pickLists}
          onClose={() => setFormTarget(null)}
          onSaved={(saved) => {
            if (formTarget === "new") {
              setPresets((prev) => [...prev, saved]);
              setSelectedPresetId(saved.id);
              setPresetStatus({ text: `Created "${saved.name}".`, kind: "ok" });
            } else {
              replacePreset(saved);
              setPresetStatus({ text: `Saved "${saved.name}".`, kind: "ok" });
            }
            setFormTarget(null);
          }}
        />
      )}

      <Modal
        title="Delete preset?"
        open={deleteTarget !== null}
        size="small"
        onClose={() => setDeleteTarget(null)}
        footer={
          <>
            <button
              className="btn"
              type="button"
              onClick={() => setDeleteTarget(null)}
            >
              Cancel
            </button>
            <button
              className="btn danger"
              type="button"
              onClick={() =>
                deleteTarget && void handleDeletePreset(deleteTarget)
              }
            >
              Delete preset
            </button>
          </>
        }
      >
        <p className={styles.confirmText}>
          “{deleteTarget?.name}” and its titles will be removed. Catalog slots
          that show it become unassigned.
        </p>
      </Modal>
    </div>
  );
}
