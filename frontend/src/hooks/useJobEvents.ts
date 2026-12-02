import { useEffect, useRef } from "react";
import { apiClient, extractErrorDetail } from "../api/client";
import type { components } from "../api/schema";

type JobOut = components["schemas"]["JobOut"];
type RunEventOut = components["schemas"]["RunEventOut"];

const TERMINAL_JOB_STATUSES = new Set([
  "succeeded",
  "failed",
  "cancelled",
  "paused",
]);
const MAX_CONSECUTIVE_ERRORS = 3;

export interface UseJobEventsOptions {
  jobId: string | null;
  onStep?: (event: RunEventOut) => void;
  onTerminal?: (job: JobOut, events: RunEventOut[]) => void;
  onError?: (message: string) => void;
}

/**
 * Stream live job progress over SSE (`/api/jobs/{jobId}/events`) and reconcile via
 * `GET /api/jobs/{jobId}` when the stream errors or drops.
 */
export function useJobEvents({
  jobId,
  onStep,
  onTerminal,
  onError,
}: UseJobEventsOptions): void {
  const onStepRef = useRef(onStep);
  const onTerminalRef = useRef(onTerminal);
  const onErrorRef = useRef(onError);

  useEffect(() => {
    onStepRef.current = onStep;
    onTerminalRef.current = onTerminal;
    onErrorRef.current = onError;
  });

  useEffect(() => {
    if (!jobId || typeof EventSource === "undefined") {
      return;
    }

    let closed = false;
    let terminalFired = false;
    let errorCount = 0;
    let reconciling = false;
    const events: RunEventOut[] = [];
    const seenIds = new Set<number>();

    const source = new EventSource(`/api/jobs/${jobId}/events`);

    const close = () => {
      if (!closed) {
        closed = true;
        source.close();
      }
    };

    const recordEvent = (ev: RunEventOut): boolean => {
      if (seenIds.has(ev.id)) {
        return false;
      }
      seenIds.add(ev.id);
      events.push(ev);
      return true;
    };

    const fireTerminal = (job: JobOut) => {
      if (terminalFired) {
        return;
      }
      terminalFired = true;
      close();
      onTerminalRef.current?.(job, [...events]);
    };

    const handleStep = (event: MessageEvent<string>) => {
      if (closed) {
        return;
      }
      errorCount = 0;
      try {
        const parsed = JSON.parse(event.data) as RunEventOut;
        if (recordEvent(parsed)) {
          onStepRef.current?.(parsed);
        }
      } catch {
        // Ignore malformed event payloads
      }
    };

    const handleStatus = (event: MessageEvent<string>) => {
      if (closed) {
        return;
      }
      try {
        const parsed = JSON.parse(event.data) as JobOut;
        fireTerminal(parsed);
      } catch {
        close();
      }
    };

    const reconcile = async () => {
      try {
        const { data, error } = await apiClient.GET("/api/jobs/{job_id}", {
          params: { path: { job_id: jobId } },
        });
        if (closed) {
          return;
        }
        if (error || !data) {
          close();
          onErrorRef.current?.(
            extractErrorDetail(error, "Lost connection to job progress."),
          );
          return;
        }
        for (const ev of data.events ?? []) {
          if (recordEvent(ev)) {
            onStepRef.current?.(ev);
          }
        }
        if (TERMINAL_JOB_STATUSES.has(data.job.status)) {
          fireTerminal(data.job);
          return;
        }
        if (errorCount >= MAX_CONSECUTIVE_ERRORS) {
          close();
          onErrorRef.current?.("Lost connection to job progress.");
        }
      } catch {
        if (closed) {
          return;
        }
        close();
        onErrorRef.current?.("Lost connection to job progress.");
      } finally {
        reconciling = false;
      }
    };

    const handleError = () => {
      if (closed || reconciling) {
        return;
      }
      reconciling = true;
      errorCount += 1;
      void reconcile();
    };

    source.addEventListener("step", handleStep as EventListener);
    source.addEventListener("status", handleStatus as EventListener);
    source.addEventListener("error", handleError);

    return () => {
      close();
      source.removeEventListener("step", handleStep as EventListener);
      source.removeEventListener("status", handleStatus as EventListener);
      source.removeEventListener("error", handleError);
    };
  }, [jobId]);
}
