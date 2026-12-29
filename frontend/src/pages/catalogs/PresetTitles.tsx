import { type ReactNode, useCallback, useEffect, useState } from "react";
import { apiClient, extractErrorDetail } from "../../api/client";
import type { components } from "../../api/schema";
import styles from "./PresetTitles.module.css";

type PresetTitleOut = components["schemas"]["PresetTitleOut"];
type VetoKind = components["schemas"]["VetoOut"]["kind"];

/** Titles are keyed by TMDB `(media_type, tmdb_id)`; `imdb_id` may be missing. */
type TitleKey = Pick<PresetTitleOut, "media_type" | "tmdb_id">;

function sameTitle(a: TitleKey, b: TitleKey): boolean {
  return a.media_type === b.media_type && a.tmdb_id === b.tmdb_id;
}

function titleKey(title: TitleKey): string {
  return `${title.media_type}:${title.tmdb_id}`;
}

function vetoPath(title: TitleKey) {
  return {
    params: { path: { media_type: title.media_type, tmdb_id: title.tmdb_id } },
  };
}

interface RecentVeto extends TitleKey {
  name: string;
  kind: VetoKind;
  previousVeto: VetoKind | null;
}

const VETO_LABELS: Record<VetoKind, string> = {
  seen: "Seen",
  not_for_me: "Not for me",
};

export interface PresetTitlesProps {
  presetId: string;
  /** Titles that can still be served: not watched, dropped or vetoed. */
  remainingCount: number;
  /** Changing it reloads the titles (after a Regenerate finishes). */
  reloadKey: number;
  /** Called after a veto is saved or undone, which changes `remainingCount`. */
  onVetoChange?: () => void;
  /** Shown at the right of the header: the Regenerate button. */
  action?: ReactNode;
  /** Shown under the header: notices and the latest run. */
  children?: ReactNode;
}

export function PresetTitles({
  presetId,
  remainingCount,
  reloadKey,
  onVetoChange,
  action,
  children,
}: PresetTitlesProps) {
  const [titles, setTitles] = useState<PresetTitleOut[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastVeto, setLastVeto] = useState<RecentVeto | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    const {
      data,
      error: apiError,
      response,
    } = await apiClient.GET("/api/presets/{preset_id}/titles", {
      params: { path: { preset_id: presetId } },
    });
    setLoading(false);
    if (response.ok && data) {
      setTitles(data.titles);
    } else if (response.status !== 401) {
      setError(extractErrorDetail(apiError, "Could not load preset titles."));
    }
  }, [presetId]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: `reloadKey` is the reload trigger
  useEffect(() => {
    setError(null);
    setLastVeto(null);
    void load();
  }, [load, reloadKey]);

  function setVeto(title: TitleKey, kind: VetoKind | null) {
    setTitles((prev) =>
      prev.map((t) => (sameTitle(t, title) ? { ...t, veto_kind: kind } : t)),
    );
    onVetoChange?.();
  }

  async function handleVeto(title: PresetTitleOut, kind: VetoKind) {
    setError(null);
    const previousVeto = title.veto_kind ?? null;
    const {
      data,
      error: apiError,
      response,
    } = await apiClient.PUT("/api/vetoes/{media_type}/{tmdb_id}", {
      ...vetoPath(title),
      body: { kind },
    });
    if (response.ok && data) {
      setVeto(title, data.kind);
      setLastVeto({
        media_type: title.media_type,
        tmdb_id: title.tmdb_id,
        name: title.name,
        kind: data.kind,
        previousVeto,
      });
    } else if (response.status !== 401) {
      setError(extractErrorDetail(apiError, "Could not save veto."));
    }
  }

  async function handleUndo(title: TitleKey, previousVeto: VetoKind | null) {
    setError(null);
    const clearLast = () =>
      setLastVeto((prev) => (prev && sameTitle(prev, title) ? null : prev));
    if (previousVeto !== null) {
      const {
        data,
        error: apiError,
        response,
      } = await apiClient.PUT("/api/vetoes/{media_type}/{tmdb_id}", {
        ...vetoPath(title),
        body: { kind: previousVeto },
      });
      if (response.ok && data) {
        setVeto(title, data.kind);
        clearLast();
      } else if (response.status !== 401) {
        setError(extractErrorDetail(apiError, "Could not restore veto."));
      }
      return;
    }
    const { error: apiError, response } = await apiClient.DELETE(
      "/api/vetoes/{media_type}/{tmdb_id}",
      vetoPath(title),
    );
    if (response.ok) {
      setVeto(title, null);
      clearLast();
    } else if (response.status !== 401) {
      setError(extractErrorDetail(apiError, "Could not remove veto."));
    }
  }

  return (
    <section aria-label="Preset titles">
      <div className={styles.header}>
        <div className={styles.heading}>
          <h3>Preset titles</h3>
          {titles.length > 0 && (
            <span className="muted">
              {titles.length} titles · {remainingCount} remaining
            </span>
          )}
        </div>
        {action}
      </div>
      <p className={styles.hint}>
        What this catalog shows in your addon app. Regenerating picks a fresh
        set that fits the prompt and your taste. A narrow prompt can give fewer
        titles rather than filling up with ones that don&apos;t fit. Titles you
        watch, or mark Seen or Not for me, drop out, and a preset in a catalog
        slot refills by itself when few remain.
      </p>
      {children}

      {lastVeto && (
        <div className={styles.undoBanner} role="status">
          <span>
            Marked <strong>{lastVeto.name}</strong> as{" "}
            {VETO_LABELS[lastVeto.kind]}.
          </span>
          <button
            className="btn small"
            type="button"
            onClick={() => void handleUndo(lastVeto, lastVeto.previousVeto)}
          >
            Undo
          </button>
        </div>
      )}
      {error && <div className="status err">{error}</div>}

      {loading && titles.length === 0 ? (
        <p className="muted">Loading titles...</p>
      ) : titles.length === 0 ? (
        <p className={styles.empty}>
          No titles in this preset yet. Regenerate to fill it.
        </p>
      ) : (
        <div className={styles.grid}>
          {titles.map((title, index) => (
            <article
              key={titleKey(title)}
              data-title-key={titleKey(title)}
              className={
                title.veto_kind
                  ? `${styles.card} ${styles.vetoed}`
                  : styles.card
              }
            >
              <div className={styles.posterWrap}>
                <img
                  className={styles.poster}
                  src={title.poster}
                  alt={title.name}
                  loading="lazy"
                  onError={(e) => {
                    // A missing poster leaves the name on a blank card, not a broken image.
                    e.currentTarget.style.visibility = "hidden";
                  }}
                />
                {/* Titles arrive ordered by rank; show their place from 1. */}
                <span className={styles.rank}>{index + 1}</span>
                {title.veto_kind && (
                  <span className={styles.vetoBadge}>
                    {VETO_LABELS[title.veto_kind]}
                  </span>
                )}
              </div>
              <div className={styles.body}>
                <div className={styles.name}>{title.name}</div>
                <div className={styles.sub}>
                  {title.year != null && <span>{title.year}</span>}
                  {title.rating != null && (
                    <span>★ {title.rating.toFixed(1)}</span>
                  )}
                </div>
                {(title.blurb || title.description) && (
                  <p className={styles.desc}>
                    {title.blurb || title.description}
                  </p>
                )}
                <div className={styles.actions}>
                  {title.veto_kind ? (
                    <button
                      className="btn small"
                      type="button"
                      onClick={() => void handleUndo(title, null)}
                    >
                      Undo
                    </button>
                  ) : (
                    <>
                      <button
                        className="btn small"
                        type="button"
                        onClick={() => void handleVeto(title, "seen")}
                      >
                        Seen
                      </button>
                      <button
                        className="btn small"
                        type="button"
                        onClick={() => void handleVeto(title, "not_for_me")}
                      >
                        Not for me
                      </button>
                    </>
                  )}
                </div>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
