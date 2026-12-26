import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { AuthProvider } from "../auth/AuthContext";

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

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const IMPORT_JOB_ID = "ffffffff-ffff-ffff-ffff-ffffffffffff";

function importJob(status: string, extra: Record<string, unknown> = {}) {
  return {
    id: IMPORT_JOB_ID,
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

async function openTab(name: "Overview" | "Letterboxd" | "Simkl") {
  await userEvent.click(await screen.findByRole("tab", { name }));
}

function renderSourcesApp() {
  return render(
    <MemoryRouter initialEntries={["/sources"]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("SourcesPage", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    MockEventSource.instances = [];
    vi.stubGlobal("EventSource", MockEventSource);
    vi.stubGlobal("fetch", fetchMock);
    fetchMock.mockReset();
  });

  afterEach(() => {
    // Unmount first: otherwise the page can issue a request after `fetch` is unstubbed, which
    // escapes the mock and hits the real network.
    cleanup();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  /** Method and path of every request issued so far. */
  function issuedRequests(): string[] {
    return fetchMock.mock.calls.map(([input, init]) => {
      const req =
        input instanceof Request
          ? input
          : new Request(new URL(String(input), "http://localhost"), init);
      return `${req.method.toUpperCase()} ${new URL(req.url, "http://localhost").pathname}`;
    });
  }

  it("supports previewing/adding RSS, role updates, refresh, remove, ZIP import, and import issue resolution", async () => {
    const user = userEvent.setup();

    let sources = [
      {
        id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        kind: "lb_diary_rss",
        external_key: "alice",
        label: "Letterboxd RSS (@alice)",
        url: "https://letterboxd.com/alice/rss/",
        role: "self",
        item_count: 12,
        last_refreshed_at: "2026-11-22T10:00:00Z",
        last_error: null,
        created_at: "2026-11-22T09:00:00Z",
        updated_at: "2026-11-22T10:00:00Z",
      },
    ];

    let issues = [
      {
        id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        source_id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
        item_kind: "watched",
        raw_title: "Ambiguous Film",
        raw_year: 2020,
        letterboxd_url: "https://letterboxd.com/film/ambiguous-film/",
        rating: 4.0,
        watched_at: "2026-11-20T00:00:00Z",
        confidence: 0.65,
        candidate_matches: [
          {
            media_type: "movie",
            tmdb_id: 603,
            name: "The Matrix",
            year: 1999,
            confidence: 0.65,
          },
        ],
        status: "pending",
        resolved_media_type: null,
        resolved_tmdb_id: null,
        created_at: "2026-11-22T09:30:00Z",
        updated_at: "2026-11-22T09:30:00Z",
      },
      {
        id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
        source_id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
        item_kind: "rating",
        raw_title: "Unknown Short",
        raw_year: 2021,
        letterboxd_url: null,
        rating: 3.5,
        watched_at: null,
        confidence: 0.0,
        candidate_matches: [],
        status: "pending",
        resolved_media_type: null,
        resolved_tmdb_id: null,
        created_at: "2026-11-22T09:31:00Z",
        updated_at: "2026-11-22T09:31:00Z",
      },
    ];

    fetchMock.mockImplementation(async (input, init) => {
      const req =
        input instanceof Request
          ? input
          : new Request(new URL(String(input), "http://localhost"), init);
      const url = new URL(req.url, "http://localhost");
      const key = `${req.method.toUpperCase()} ${url.pathname}`;
      if (key === "GET /api/auth/me") {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          username: "archit",
        });
      }
      if (key === "GET /api/simkl/connection") {
        return jsonResponse({ configured: false, connected: false });
      }
      if (key === "GET /api/sources") {
        return jsonResponse({ sources });
      }
      if (key === "POST /api/sources/preview") {
        return jsonResponse({
          kind: "lb_diary_rss",
          username: "bob",
          label: "Letterboxd RSS (@bob)",
          url: "https://letterboxd.com/bob/rss/",
          entry_count: 2,
          recent_titles: [
            {
              title: "The Matrix",
              year: 1999,
              rating: 4.5,
              watched_at: null,
              tmdb_id: 603,
            },
          ],
        });
      }
      if (key === "POST /api/sources") {
        const created = {
          id: "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
          kind: "lb_diary_rss",
          external_key: "bob",
          label: "Letterboxd RSS (@bob)",
          url: "https://letterboxd.com/bob/rss/",
          role: "taste",
          item_count: 2,
          last_refreshed_at: "2026-11-22T11:00:00Z",
          last_error: null,
          created_at: "2026-11-22T11:00:00Z",
          updated_at: "2026-11-22T11:00:00Z",
        };
        sources = [created, ...sources];
        return jsonResponse(created, 201);
      }
      if (
        url.pathname.startsWith("/api/sources/") &&
        req.method.toUpperCase() === "PATCH"
      ) {
        const id = url.pathname.split("/")[3];
        const body = (await req.json()) as { role: string };
        sources = sources.map((s) =>
          s.id === id ? { ...s, role: body.role } : s,
        );
        return jsonResponse(sources.find((s) => s.id === id));
      }
      if (
        url.pathname.endsWith("/refresh") &&
        req.method.toUpperCase() === "POST"
      ) {
        const id = url.pathname.split("/")[3];
        sources = sources.map((s) =>
          s.id === id ? { ...s, item_count: 15 } : s,
        );
        return jsonResponse(sources.find((s) => s.id === id));
      }
      if (
        url.pathname.startsWith("/api/sources/") &&
        req.method.toUpperCase() === "DELETE"
      ) {
        const id = url.pathname.split("/")[3];
        sources = sources.filter((s) => s.id !== id);
        return jsonResponse({ message: "Source removed." });
      }
      if (key === "POST /api/sources/import-zip") {
        return jsonResponse(importJob("queued"), 202);
      }
      if (key === "GET /api/import-issues") {
        return jsonResponse({ issues, pending_count: issues.length });
      }
      if (
        url.pathname.endsWith("/resolve") &&
        req.method.toUpperCase() === "POST"
      ) {
        const id = url.pathname.split("/")[3];
        issues = issues.filter((i) => i.id !== id);
        return jsonResponse({ id, status: "resolved" });
      }
      if (
        url.pathname.endsWith("/dismiss") &&
        req.method.toUpperCase() === "POST"
      ) {
        const id = url.pathname.split("/")[3];
        issues = issues.filter((i) => i.id !== id);
        return jsonResponse({ id, status: "dismissed" });
      }
      return jsonResponse({ detail: `Unexpected ${key}` }, 500);
    });

    renderSourcesApp();

    await screen.findByText("Letterboxd RSS (@alice)");
    expect(screen.getByText("Import Issues (2)")).toBeInTheDocument();

    // Preview and add a new RSS source
    await openTab("Letterboxd");
    const input = screen.getByLabelText("Letterboxd profile URL or username");
    await user.type(input, "bob");
    await user.click(screen.getByRole("button", { name: "Preview" }));
    await screen.findByText("Letterboxd RSS (@bob)");
    await user.click(screen.getByRole("button", { name: "Add source" }));
    await screen.findByText("Added Letterboxd RSS (@bob) (2 items).");

    // Update role on alice's source
    await openTab("Overview");
    const aliceRole = screen.getByLabelText("Role for Letterboxd RSS (@alice)");
    expect(
      Array.from((aliceRole as HTMLSelectElement).options, (o) => [
        o.value,
        o.text,
      ]),
    ).toEqual([
      ["self", "My history"],
      ["taste", "Inspiration (a friend's taste)"],
      ["pick_list", "Pick list (recommend from it)"],
    ]);
    await user.selectOptions(aliceRole, "taste");
    await waitFor(() => {
      expect((aliceRole as HTMLSelectElement).value).toBe("taste");
    });

    // Refresh alice's source
    const refreshButtons = screen.getAllByRole("button", { name: "Refresh" });
    await user.click(refreshButtons[1]);
    await screen.findByText("Refreshed Letterboxd RSS (@alice) (15 items).");

    // Upload a ZIP
    await openTab("Letterboxd");
    const fileInput = screen.getByLabelText("Letterboxd export ZIP file");
    const zipFile = new File(
      [new Uint8Array([80, 75, 5, 6])],
      "letterboxd.zip",
      {
        type: "application/zip",
      },
    );
    await user.upload(fileInput, zipFile);
    await user.click(screen.getByRole("button", { name: "Import ZIP" }));
    // The upload returns a job; the page follows it via SSE (useJobEvents) until it ends.
    await waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    const sse = MockEventSource.instances[0];
    expect(sse.url).toBe(`/api/jobs/${IMPORT_JOB_ID}/events`);

    act(() => {
      sse.emit("step", {
        id: 1,
        step: "match",
        message: "Matching 6 rows against TMDB",
        payload: null,
        created_at: "2026-11-22T12:00:01Z",
      });
    });
    await screen.findByText("Importing: Matching 6 rows against TMDB");
    expect(screen.getByRole("button", { name: "Import ZIP" })).toBeDisabled();

    const beforeReloadCount = issuedRequests().length;
    act(() => {
      sse.emit("step", {
        id: 2,
        step: "import",
        message: "Imported 5 titles; 1 to review.",
        payload: {
          matched_count: 5,
          issue_count: 1,
          skipped_count: 0,
          source_count: 2,
        },
        created_at: "2026-11-22T12:00:05Z",
      });
      sse.emit("status", importJob("succeeded"));
    });
    await screen.findByText("Imported 5 items (1 issues to review).");
    expect(sse.closed).toBe(true);
    // The source list and import issues are reloaded once the job succeeds.
    await waitFor(() => {
      const afterJob = issuedRequests().slice(beforeReloadCount);
      expect(afterJob).toEqual(
        expect.arrayContaining(["GET /api/sources", "GET /api/import-issues"]),
      );
    });

    // Resolve first issue via candidate button
    await openTab("Overview");
    await user.click(
      screen.getByRole("button", { name: /Pick: The Matrix \(1999\) — #603/ }),
    );
    await screen.findByText("Resolved to TMDB #603.");

    // Dismiss second issue
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    await screen.findByText("No pending import issues.");

    // Remove a source
    const removeButtons = screen.getAllByRole("button", { name: "Remove" });
    await user.click(removeButtons[0]);
    await screen.findByText("Source removed.");
  }, 20000);

  /** Answer the requests the page makes on load, plus `extra` routes keyed "METHOD /path". */
  function installApi(
    extra: Record<string, (req: Request) => Response | Promise<Response>>,
  ) {
    fetchMock.mockImplementation(async (input, init) => {
      const req =
        input instanceof Request
          ? input
          : new Request(new URL(String(input), "http://localhost"), init);
      const url = new URL(req.url, "http://localhost");
      const key = `${req.method.toUpperCase()} ${url.pathname}`;
      const handler = extra[key];
      if (handler) return handler(req);
      if (key === "GET /api/auth/me") {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          username: "archit",
        });
      }
      if (key === "GET /api/sources") return jsonResponse({ sources: [] });
      if (key === "GET /api/import-issues") {
        return jsonResponse({ issues: [], pending_count: 0 });
      }
      if (key === "GET /api/simkl/connection") {
        return jsonResponse({ configured: false, connected: false });
      }
      return jsonResponse({ detail: `Unexpected ${key}` }, 500);
    });
  }

  async function chooseZip(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText("No taste sources yet.", { exact: false });
    const file = new File([new Uint8Array([80, 75, 5, 6])], "letterboxd.zip", {
      type: "application/zip",
    });
    await openTab("Letterboxd");
    await user.upload(
      screen.getByLabelText("Letterboxd export ZIP file"),
      file,
    );
    await user.click(screen.getByRole("button", { name: "Import ZIP" }));
  }

  it.each([
    [422, "missing required API keys: tmdb"],
    [
      409,
      "TMDB key paused: rejected. Replace your TMDB key in Settings to resume.",
    ],
    [413, "Export ZIP exceeds the 50 MB size limit."],
  ])(
    "shows the %i detail when the ZIP upload is rejected",
    async (status, detail) => {
      const user = userEvent.setup();
      installApi({
        "POST /api/sources/import-zip": () => jsonResponse({ detail }, status),
      });
      renderSourcesApp();

      await chooseZip(user);

      await screen.findByText(detail);
      expect(screen.getByRole("button", { name: "Import ZIP" })).toBeEnabled();
      expect(issuedRequests()).not.toContain(`GET /api/jobs/${IMPORT_JOB_ID}`);
    },
  );

  it("shows why an import job failed and reloads the sources", async () => {
    const user = userEvent.setup();
    installApi({
      "POST /api/sources/import-zip": () =>
        jsonResponse(importJob("queued"), 202),
    });
    renderSourcesApp();

    await chooseZip(user);
    await waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    act(() => {
      MockEventSource.instances[0].emit(
        "status",
        importJob("failed", {
          last_error: "Uploaded file is not a valid ZIP archive.",
        }),
      );
    });

    await screen.findByText(
      "Import failed: Uploaded file is not a valid ZIP archive.",
    );
    await waitFor(() => {
      const requests = issuedRequests();
      expect(requests.filter((r) => r === "GET /api/sources")).toHaveLength(2);
    });
    expect(screen.queryByText(/^Importing:/)).not.toBeInTheDocument();
  });

  it("stops following a paused import and shows the reason", async () => {
    const user = userEvent.setup();
    installApi({
      "POST /api/sources/import-zip": () =>
        jsonResponse(importJob("queued"), 202),
    });
    renderSourcesApp();

    await chooseZip(user);
    await waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    act(() => {
      MockEventSource.instances[0].emit(
        "status",
        importJob("paused", {
          paused_reason:
            "TMDB key paused: rejected. Replace your TMDB key in Settings to resume.",
        }),
      );
    });

    await screen.findByText(/^Import paused: TMDB key paused/);
    await waitFor(() => {
      expect(
        issuedRequests().filter((r) => r === "GET /api/sources"),
      ).toHaveLength(2);
    });
  });

  it("resumes live SSE progress on load when active_import_job_id is present", async () => {
    let sourcesCalls = 0;
    installApi({
      "GET /api/sources": () => {
        sourcesCalls += 1;
        return jsonResponse({
          sources: [],
          active_import_job_id: sourcesCalls === 1 ? IMPORT_JOB_ID : null,
        });
      },
    });
    renderSourcesApp();

    await waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    const sse = MockEventSource.instances[0];
    expect(sse.url).toBe(`/api/jobs/${IMPORT_JOB_ID}/events`);
    await openTab("Letterboxd");
    expect(
      await screen.findByText("Importing: Waiting for a worker..."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import ZIP" })).toBeDisabled();

    act(() => {
      sse.emit("step", {
        id: 1,
        step: "import",
        message: "Imported 3 titles; 0 to review.",
        payload: {
          matched_count: 3,
          issue_count: 0,
          skipped_count: 0,
          source_count: 1,
        },
        created_at: "2026-11-22T12:00:05Z",
      });
      sse.emit("status", importJob("succeeded"));
    });

    await screen.findByText("Imported 3 items (0 issues to review).");
    expect(sse.closed).toBe(true);
    await waitFor(() => expect(sourcesCalls).toBe(2));
  });

  it("does not preview on keystrokes, previews on Letterboxd URL paste or submit, and ignores stale responses", async () => {
    const user = userEvent.setup();
    let previewCalls = 0;
    const pendingResolvers: Array<(resp: Response) => void> = [];

    installApi({
      "POST /api/sources/preview": async (req) => {
        previewCalls += 1;
        const body = (await req.json()) as { input: string };
        if (body.input === "slow-user") {
          return await new Promise<Response>((resolve) => {
            pendingResolvers.push(resolve);
          });
        }
        return jsonResponse({
          kind: "lb_diary_rss",
          username: body.input.includes("bob") ? "bob" : "fast",
          label: body.input.includes("bob")
            ? "Letterboxd RSS (@bob)"
            : "Letterboxd RSS (@fast)",
          url: "https://letterboxd.com/bob/rss/",
          entry_count: 1,
          recent_titles: [],
        });
      },
    });
    renderSourcesApp();
    await openTab("Letterboxd");

    const input = await screen.findByLabelText(
      "Letterboxd profile URL or username",
    );

    // Typing a Letterboxd URL character by character must not spam preview.
    await user.type(input, "https://letterboxd.com/alice/");
    expect(previewCalls).toBe(0);

    // Pasting a Letterboxd URL triggers preview immediately.
    await user.clear(input);
    await user.click(input);
    await user.paste("https://letterboxd.com/bob/");
    await screen.findByText("Letterboxd RSS (@bob)");
    expect(previewCalls).toBe(1);

    // Stale out-of-order response from an earlier preview is ignored.
    await user.clear(input);
    await user.type(input, "slow-user");
    await user.click(screen.getByRole("button", { name: "Preview" }));
    await waitFor(() => expect(pendingResolvers).toHaveLength(1));

    await user.clear(input);
    await user.click(input);
    await user.paste("https://letterboxd.com/fast/");
    await screen.findByText("Letterboxd RSS (@fast)");

    // Resolve the stale first request with an error; the newer preview remains intact.
    pendingResolvers[0](jsonResponse({ detail: "Stale failure" }, 404));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByText("Letterboxd RSS (@fast)")).toBeInTheDocument();
    expect(screen.queryByText("Stale failure")).not.toBeInTheDocument();
  });

  it("shows when each source was last refreshed or imported", async () => {
    installApi({
      "GET /api/sources": () =>
        jsonResponse({
          sources: [
            {
              id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
              kind: "lb_profile_csv",
              external_key: "profile",
              label: "Letterboxd Export (@alice)",
              url: null,
              role: "self",
              item_count: 4,
              last_refreshed_at: "2026-11-22T10:00:00Z",
              last_error: null,
              created_at: "2026-11-22T09:00:00Z",
              updated_at: "2026-11-22T10:00:00Z",
            },
            {
              id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
              kind: "lb_diary_rss",
              external_key: "bob",
              label: "Letterboxd RSS (@bob)",
              url: "https://letterboxd.com/bob/rss/",
              role: "taste",
              item_count: 2,
              last_refreshed_at: null,
              last_error: null,
              created_at: "2026-11-22T09:00:00Z",
              updated_at: "2026-11-22T10:00:00Z",
            },
          ],
        }),
    });
    renderSourcesApp();

    await screen.findByText("Letterboxd Export (@alice)");
    const when = new Date("2026-11-22T10:00:00Z").toLocaleString();
    expect(screen.getByText(`Imported: ${when}`)).toBeInTheDocument();
    expect(screen.getByText("Refreshed: Never")).toBeInTheDocument();
  });

  it("resolves an issue to the candidate's own media type", async () => {
    const user = userEvent.setup();
    const resolved: unknown[] = [];
    installApi({
      "GET /api/import-issues": () =>
        jsonResponse({
          pending_count: 1,
          issues: [
            {
              id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
              source_id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
              item_kind: "watched",
              raw_title: "Breaking Bad",
              raw_year: 2008,
              letterboxd_url: null,
              rating: null,
              watched_at: null,
              confidence: 0.6,
              candidate_matches: [
                {
                  media_type: "series",
                  tmdb_id: 1396,
                  name: "Breaking Bad",
                  year: 2008,
                  confidence: 0.6,
                },
              ],
              status: "pending",
              resolved_media_type: null,
              resolved_tmdb_id: null,
              created_at: "2026-11-22T09:30:00Z",
              updated_at: "2026-11-22T09:30:00Z",
            },
          ],
        }),
      "POST /api/import-issues/bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb/resolve":
        async (req) => {
          resolved.push(await req.json());
          return jsonResponse({ status: "resolved" });
        },
    });
    renderSourcesApp();

    await user.click(
      await screen.findByRole("button", { name: /Pick: Breaking Bad/ }),
    );

    await screen.findByText("Resolved to TMDB #1396.");
    expect(resolved).toEqual([{ media_type: "series", tmdb_id: 1396 }]);
  });

  it("hides Watch History Priority with fewer than 2 self sources and reorders per scope when 2+ exist", async () => {
    const user = userEvent.setup();
    const simklId = "11111111-1111-1111-1111-111111111111";
    const rssId = "22222222-2222-2222-2222-222222222222";
    const tasteId = "33333333-3333-3333-3333-333333333333";

    const baseSources = [
      {
        id: simklId,
        kind: "simkl",
        external_key: "account",
        label: "Simkl (alice)",
        url: null,
        role: "self",
        item_count: 10,
        last_refreshed_at: "2026-11-22T10:00:00Z",
        last_error: null,
        created_at: "2026-11-22T09:00:00Z",
        updated_at: "2026-11-22T10:00:00Z",
      },
      {
        id: tasteId,
        kind: "lb_diary_rss",
        external_key: "friend",
        label: "Letterboxd RSS (@friend)",
        url: "https://letterboxd.com/friend/rss/",
        role: "taste",
        item_count: 5,
        last_refreshed_at: "2026-11-22T10:00:00Z",
        last_error: null,
        created_at: "2026-11-22T09:00:00Z",
        updated_at: "2026-11-22T10:00:00Z",
      },
    ];

    // First: only 1 self source (Simkl) + 1 taste source -> priority card stays hidden.
    let currentSources = [...baseSources];
    let priorities = { movie: [simklId], series: [simklId] };
    const putBodies: Array<{ scope: string; source_ids: string[] }> = [];

    installApi({
      "GET /api/sources": () =>
        jsonResponse({
          sources: currentSources,
          self_priorities: priorities,
        }),
      "PUT /api/sources/priority": async (req) => {
        const body = (await req.json()) as {
          scope: "movie" | "series";
          source_ids: string[];
        };
        putBodies.push(body);
        priorities = { ...priorities, [body.scope]: body.source_ids };
        return jsonResponse({
          sources: currentSources,
          self_priorities: priorities,
        });
      },
    });

    const firstRender = renderSourcesApp();
    await screen.findByText("Letterboxd RSS (@friend)");
    expect(
      screen.queryByText("Watch History Priority"),
    ).not.toBeInTheDocument();
    firstRender.unmount();

    // Second: 2 self sources (Simkl + Letterboxd RSS) -> priority card renders and reorders per scope.
    currentSources = [
      ...baseSources,
      {
        id: rssId,
        kind: "lb_diary_rss",
        external_key: "alice",
        label: "Letterboxd RSS (@alice)",
        url: "https://letterboxd.com/alice/rss/",
        role: "self",
        item_count: 12,
        last_refreshed_at: "2026-11-22T10:00:00Z",
        last_error: null,
        created_at: "2026-11-22T09:00:00Z",
        updated_at: "2026-11-22T10:00:00Z",
      },
    ];
    priorities = {
      movie: [simklId, rssId],
      series: [simklId, rssId],
    };

    renderSourcesApp();
    const prioritySection = await screen.findByRole("region", {
      name: "Watch History Priority",
    });
    expect(prioritySection).toBeInTheDocument();

    // Movies is active by default: #1 Simkl (alice), #2 Letterboxd RSS (@alice).
    expect(screen.getByRole("tab", { name: "Movies" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByText(/Ordering for/).textContent).toContain(
      "Series currently use the same order.",
    );
    const moviesList = screen.getByRole("list", {
      name: "Movies priority order",
    });
    const labels = () =>
      within(moviesList)
        .getAllByRole("listitem")
        .map((li) => li.textContent);
    expect(within(moviesList).queryByText("Move up")).not.toBeInTheDocument();

    // Drag Letterboxd RSS (@alice) above Simkl in the Movies scope.
    const rows = within(moviesList).getAllByRole("listitem");
    const dataTransfer = {
      setData: () => {},
      effectAllowed: "",
      dropEffect: "",
    };
    fireEvent.dragStart(rows[1], { dataTransfer });
    fireEvent.dragOver(rows[0], { dataTransfer });
    fireEvent.drop(rows[0], { dataTransfer });
    await waitFor(() => {
      expect(putBodies).toEqual([
        { scope: "movie", source_ids: [rssId, simklId] },
      ]);
    });
    await waitFor(() =>
      expect(labels()[0]).toContain("Letterboxd RSS (@alice)"),
    );
    expect(screen.getByText(/Ordering for/).textContent).toContain(
      "Series use a different order.",
    );

    // Switch to Series: it is clearly labelled and still has the old order.
    await user.click(screen.getByRole("tab", { name: "Series" }));
    expect(screen.getByRole("tab", { name: "Series" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const seriesList = screen.getByRole("list", {
      name: "Series priority order",
    });
    expect(
      within(seriesList).getAllByRole("listitem")[0].textContent,
    ).toContain("Simkl (alice)");

    // Keyboard: ArrowDown on the Simkl handle moves it down in Series.
    const handle = within(seriesList).getByRole("button", {
      name: "Reorder Simkl (alice)",
    });
    fireEvent.keyDown(handle, { key: "ArrowDown" });
    await waitFor(() => {
      expect(putBodies).toEqual([
        { scope: "movie", source_ids: [rssId, simklId] },
        { scope: "series", source_ids: [rssId, simklId] },
      ]);
    });
  });
});
