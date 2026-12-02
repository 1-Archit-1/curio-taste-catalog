import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useJobEvents } from "./useJobEvents";

class MockEventSource {
  static instances: MockEventSource[] = [];
  readonly url: string;
  closed = false;
  private listeners = new Map<string, Set<EventListener>>();

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: EventListener) {
    let set = this.listeners.get(type);
    if (!set) {
      set = new Set();
      this.listeners.set(type, set);
    }
    set.add(listener);
  }

  removeEventListener(type: string, listener: EventListener) {
    this.listeners.get(type)?.delete(listener);
  }

  close() {
    this.closed = true;
  }

  emit(type: string, data?: unknown) {
    const event =
      data === undefined
        ? new Event(type)
        : new MessageEvent(type, { data: JSON.stringify(data) });
    for (const listener of this.listeners.get(type) ?? []) {
      listener(event);
    }
  }
}

function makeJob(status: string, extra: Record<string, unknown> = {}) {
  return {
    id: "job-1",
    preset_id: null,
    job_kind: "lb_import",
    status,
    trigger: "manual",
    paused_key_type: null,
    paused_reason: null,
    last_error: null,
    created_at: "2026-11-22T12:00:00Z",
    finished_at: null,
    ...extra,
  };
}

function makeEvent(id: number, step: string, message: string) {
  return {
    id,
    step,
    message,
    payload: null,
    created_at: "2026-11-22T12:00:01Z",
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("useJobEvents", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    MockEventSource.instances = [];
    vi.stubGlobal("EventSource", MockEventSource);
    vi.stubGlobal("fetch", fetchMock);
    fetchMock.mockReset();
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("streams step and status events, deduplicates by id, and closes on terminal", () => {
    const onStep = vi.fn();
    const onTerminal = vi.fn();
    const onError = vi.fn();

    const { rerender, unmount } = renderHook(
      ({ jobId, stepCb }) =>
        useJobEvents({
          jobId,
          onStep: stepCb,
          onTerminal,
          onError,
        }),
      {
        initialProps: {
          jobId: "job-1" as string | null,
          stepCb: onStep,
        },
      },
    );

    expect(MockEventSource.instances).toHaveLength(1);
    const source = MockEventSource.instances[0];
    expect(source.url).toBe("/api/jobs/job-1/events");

    // Replacing callback identities on re-render does not tear down the stream.
    const onStepReplacement = vi.fn();
    rerender({ jobId: "job-1", stepCb: onStepReplacement });
    expect(MockEventSource.instances).toHaveLength(1);
    expect(source.closed).toBe(false);

    const ev1 = makeEvent(1, "parse", "Reading export.zip");
    const ev2 = makeEvent(2, "import", "Imported 4 titles; 0 to review.");
    act(() => {
      source.emit("step", ev1);
      source.emit("step", ev1); // duplicate ignored
      source.emit("step", ev2);
    });

    expect(onStep).not.toHaveBeenCalled();
    expect(onStepReplacement).toHaveBeenCalledTimes(2);
    expect(onStepReplacement).toHaveBeenNthCalledWith(1, ev1);
    expect(onStepReplacement).toHaveBeenNthCalledWith(2, ev2);

    const terminalJob = makeJob("succeeded");
    act(() => {
      source.emit("status", terminalJob);
      source.emit("status", terminalJob); // guarded to fire at most once
    });

    expect(source.closed).toBe(true);
    expect(onTerminal).toHaveBeenCalledTimes(1);
    expect(onTerminal).toHaveBeenCalledWith(terminalJob, [ev1, ev2]);
    expect(onError).not.toHaveBeenCalled();

    unmount();
  });

  it("reconciles via GET /api/jobs/{job_id} on error and finishes when job is terminal", async () => {
    const onStep = vi.fn();
    const onTerminal = vi.fn();
    const onError = vi.fn();

    const ev1 = makeEvent(1, "parse", "Reading export.zip");
    const ev2 = makeEvent(2, "import", "Imported 5 titles; 1 to review.");
    const terminalJob = makeJob("succeeded");

    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        job: terminalJob,
        run: null,
        events: [ev1, ev2],
      }),
    );

    renderHook(() =>
      useJobEvents({
        jobId: "job-1",
        onStep,
        onTerminal,
        onError,
      }),
    );

    const source = MockEventSource.instances[0];
    act(() => {
      source.emit("step", ev1);
      source.emit("error");
    });

    await waitFor(() => {
      expect(onTerminal).toHaveBeenCalledTimes(1);
    });
    expect(source.closed).toBe(true);
    expect(onStep).toHaveBeenCalledTimes(2);
    expect(onStep).toHaveBeenNthCalledWith(1, ev1);
    expect(onStep).toHaveBeenNthCalledWith(2, ev2);
    expect(onTerminal).toHaveBeenCalledWith(terminalJob, [ev1, ev2]);
    expect(onError).not.toHaveBeenCalled();
  });

  it("retries up to 3 consecutive errors while running, resets on step, and errors at 3", async () => {
    const onStep = vi.fn();
    const onTerminal = vi.fn();
    const onError = vi.fn();

    fetchMock.mockImplementation(async () =>
      jsonResponse({
        job: makeJob("running"),
        run: null,
        events: [],
      }),
    );

    renderHook(() =>
      useJobEvents({
        jobId: "job-1",
        onStep,
        onTerminal,
        onError,
      }),
    );

    const source = MockEventSource.instances[0];

    // Two errors leave the stream open so EventSource can reconnect.
    act(() => source.emit("error"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(source.closed).toBe(false);

    act(() => source.emit("error"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(source.closed).toBe(false);

    // A step event resets the consecutive error counter.
    act(() => source.emit("step", makeEvent(1, "match", "Matching...")));

    // Three more consecutive errors close the stream and trigger onError.
    for (let i = 3; i <= 5; i++) {
      act(() => source.emit("error"));
      await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(i));
    }

    expect(source.closed).toBe(true);
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError).toHaveBeenCalledWith("Lost connection to job progress.");
    expect(onTerminal).not.toHaveBeenCalled();
  });

  it("closes and calls onError immediately if GET /api/jobs/{job_id} fails on error", async () => {
    const onError = vi.fn();

    fetchMock.mockResolvedValueOnce(
      jsonResponse({ detail: "Job not found." }, 404),
    );

    renderHook(() =>
      useJobEvents({
        jobId: "job-1",
        onError,
      }),
    );

    const source = MockEventSource.instances[0];
    act(() => source.emit("error"));

    await waitFor(() => {
      expect(onError).toHaveBeenCalledWith("Job not found.");
    });
    expect(source.closed).toBe(true);
  });

  it("closes on unmount and resets state when jobId changes", () => {
    const onTerminal = vi.fn();

    const { rerender, unmount } = renderHook(
      ({ jobId }) => useJobEvents({ jobId, onTerminal }),
      { initialProps: { jobId: "job-1" as string | null } },
    );

    const first = MockEventSource.instances[0];
    act(() => first.emit("step", makeEvent(1, "one", "First job step")));

    rerender({ jobId: "job-2" });
    expect(first.closed).toBe(true);
    expect(MockEventSource.instances).toHaveLength(2);
    const second = MockEventSource.instances[1];
    expect(second.url).toBe("/api/jobs/job-2/events");

    const ev2 = makeEvent(2, "two", "Second job step");
    act(() => {
      second.emit("step", ev2);
      second.emit("status", makeJob("succeeded", { id: "job-2" }));
    });
    expect(onTerminal).toHaveBeenCalledWith(
      expect.objectContaining({ id: "job-2", status: "succeeded" }),
      [ev2],
    );

    rerender({ jobId: null });
    expect(second.closed).toBe(true);
    expect(MockEventSource.instances).toHaveLength(2);

    unmount();
  });
});
