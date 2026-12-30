/** A small in-memory Curio API for page tests: install with `vi.stubGlobal("fetch", api.fetch)`. */
import type { components } from "../api/schema";

type PresetOut = components["schemas"]["PresetOut"];
type SlotOut = components["schemas"]["SlotOut"];
type SettingsResponse = components["schemas"]["SettingsResponse"];
type SourceOut = components["schemas"]["SourceOut"];
type PresetTitleOut = components["schemas"]["PresetTitleOut"];
type JobOut = components["schemas"]["JobOut"];
type Recipe = components["schemas"]["Recipe"];

export interface RecordedRequest {
  method: string;
  pathname: string;
  search: string;
  body: unknown;
}

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export const USER_ID = "00000000-0000-0000-0000-000000000001";
export const PRESET_ID = "11111111-1111-1111-1111-111111111111";
export const JOB_ID = "44444444-4444-4444-4444-444444444444";

export const TASTE_LED: Recipe = {
  schema_version: 1,
  prompt_type: "taste_led",
};

export function makePreset(overrides: Partial<PresetOut> = {}): PresetOut {
  return {
    id: PRESET_ID,
    name: "Noir Picks",
    media_type: "movie",
    min_rating: null,
    prompt: null,
    pick_list_source_id: null,
    recipe: TASTE_LED,
    recipe_status: null,
    recipe_error: null,
    recipe_edited: false,
    refresh_schedule: "weekly",
    titles_refreshed_at: null,
    remaining_count: 0,
    exhausted: false,
    exhausted_until: null,
    created_at: "2026-11-21T12:00:00Z",
    updated_at: "2026-11-21T12:00:00Z",
    ...overrides,
  };
}

export function makeSlots(assign: Record<string, string> = {}): SlotOut[] {
  return (["movie", "series"] as const).flatMap((mediaType) =>
    [1, 2, 3].map((n) => {
      const slotId = `curio_${mediaType}_${n}`;
      return {
        slot_id: slotId,
        name: `Curio ${mediaType === "movie" ? "Movies" : "Series"} ${n}`,
        media_type: mediaType,
        preset_id: assign[slotId] ?? null,
        preset_name: null,
      };
    }),
  );
}

export function makeSettings(
  keys: SettingsResponse["keys"] = {
    tmdb: { configured: true, last4: "1234", paused_reason: null },
    gemini: { configured: true, last4: "5678", paused_reason: null },
  },
): SettingsResponse {
  return {
    user_id: USER_ID,
    username: "alice",
    addon_manifest_url: "https://example.com/manifest.json",
    llm_provider: "gemini",
    llm_model: null,
    llm_default_models: { gemini: "gemini-3.5-flash-lite" },
    monthly_token_budget: null,
    supported_llm_providers: ["gemini"],
    jobs_paused_reason: null,
    keys,
  };
}

export function makeJob(overrides: Partial<JobOut> = {}): JobOut {
  return {
    id: JOB_ID,
    preset_id: PRESET_ID,
    job_kind: "regenerate",
    trigger: "manual",
    status: "queued",
    paused_key_type: null,
    paused_reason: null,
    last_error: null,
    created_at: "2026-11-22T12:00:00Z",
    finished_at: null,
    ...overrides,
  };
}

export function makeTitle(
  overrides: Partial<PresetTitleOut> = {},
): PresetTitleOut {
  return {
    media_type: "movie",
    tmdb_id: 603,
    imdb_id: "tt0133093",
    name: "The Matrix",
    year: 1999,
    poster: "https://image.tmdb.org/t/p/w500/matrix.jpg",
    description: "A hacker learns the truth.",
    rating: 8.7,
    blurb: null,
    rank: 1,
    watch_status: null,
    veto_kind: null,
    ...overrides,
  };
}

/** Return a Response to answer a request yourself, or `undefined` to fall through. */
export type Override = (
  request: RecordedRequest,
) => Response | undefined | Promise<Response | undefined>;

export interface FakeApiState {
  slots: SlotOut[];
  presets: PresetOut[];
  settings: SettingsResponse;
  sources: SourceOut[];
  titles: Record<string, PresetTitleOut[]>;
  /** Latest job per `${presetId}:${jobKind}`. */
  latestJobs: Record<string, JobOut | null>;
}

export function createFakeApi(initial: Partial<FakeApiState> = {}) {
  const state: FakeApiState = {
    slots: makeSlots(),
    presets: [],
    settings: makeSettings(),
    sources: [],
    titles: {},
    latestJobs: {},
    ...initial,
  };
  const requests: RecordedRequest[] = [];
  const overrides: Override[] = [];
  let nextId = 0;

  function presetFor(path: string): PresetOut | undefined {
    const id = path.split("/")[3];
    return state.presets.find((p) => p.id === id);
  }

  function savePreset(updated: PresetOut) {
    state.presets = state.presets.map((p) =>
      p.id === updated.id ? updated : p,
    );
    return updated;
  }

  async function route(req: RecordedRequest): Promise<Response> {
    for (const override of overrides) {
      const res = await override(req);
      if (res) return res;
    }
    const { method, pathname } = req;
    const body = (req.body ?? {}) as Record<string, unknown>;
    const key = `${method} ${pathname}`;

    if (key === "GET /api/auth/me") {
      return jsonResponse({ id: USER_ID, username: "alice" });
    }
    if (key === "GET /api/settings") return jsonResponse(state.settings);
    if (key === "GET /api/settings/audit") return jsonResponse({ entries: [] });
    if (key === "GET /api/slots") return jsonResponse({ slots: state.slots });
    if (key === "GET /api/sources") {
      return jsonResponse({ sources: state.sources });
    }
    if (key === "GET /api/presets") {
      return jsonResponse({ presets: state.presets });
    }
    if (method === "PUT" && pathname.startsWith("/api/slots/")) {
      const slotId = pathname.split("/")[3];
      const presetId = (body.preset_id as string | null) ?? null;
      const preset = state.presets.find((p) => p.id === presetId);
      state.slots = state.slots.map((s) =>
        s.slot_id === slotId
          ? { ...s, preset_id: presetId, preset_name: preset?.name ?? null }
          : s,
      );
      return jsonResponse(state.slots.find((s) => s.slot_id === slotId));
    }
    if (key === "POST /api/presets") {
      nextId += 1;
      const prompt = (body.prompt as string | null) ?? null;
      const created = makePreset({
        id: `99999999-9999-9999-9999-00000000000${nextId}`,
        name: String(body.name),
        media_type: body.media_type as PresetOut["media_type"],
        min_rating: (body.min_rating as number | null) ?? null,
        prompt,
        pick_list_source_id:
          (body.pick_list_source_id as string | null) ?? null,
        recipe: prompt ? null : TASTE_LED,
        recipe_status: prompt ? "compiling" : null,
        refresh_schedule:
          (body.refresh_schedule as PresetOut["refresh_schedule"]) ?? "weekly",
      });
      state.presets = [...state.presets, created];
      return jsonResponse(created, 201);
    }
    const preset = pathname.startsWith("/api/presets/")
      ? presetFor(pathname)
      : undefined;
    if (preset) {
      const tail = pathname.split("/").slice(4).join("/");
      if (method === "PATCH" && tail === "") {
        const next = { ...preset, ...body } as PresetOut & {
          discard_recipe_edits?: boolean;
        };
        delete next.discard_recipe_edits;
        if ("prompt" in body && body.prompt !== preset.prompt) {
          next.recipe_status = body.prompt ? "compiling" : null;
          if (!body.prompt) next.recipe = TASTE_LED;
        }
        return jsonResponse(savePreset(next));
      }
      if (method === "DELETE" && tail === "") {
        state.presets = state.presets.filter((p) => p.id !== preset.id);
        state.slots = state.slots.map((s) =>
          s.preset_id === preset.id
            ? { ...s, preset_id: null, preset_name: null }
            : s,
        );
        return jsonResponse({ message: "Preset deleted." });
      }
      if (method === "PUT" && tail === "recipe") {
        return jsonResponse(
          savePreset({
            ...preset,
            recipe: body as Recipe,
            recipe_status: "ready",
            recipe_edited: true,
          }),
        );
      }
      if (method === "POST" && tail === "compile") {
        const job = makeJob({ job_kind: "compile", preset_id: preset.id });
        state.latestJobs[`${preset.id}:compile`] = job;
        return jsonResponse(
          {
            preset: savePreset({ ...preset, recipe_status: "compiling" }),
            job_id: job.id,
          },
          202,
        );
      }
      if (method === "POST" && tail === "regenerate") {
        const job = makeJob({ preset_id: preset.id });
        state.latestJobs[`${preset.id}:regenerate`] = job;
        return jsonResponse(job, 202);
      }
      if (method === "GET" && tail === "jobs/latest") {
        const kind = new URLSearchParams(req.search).get("job_kind");
        const job = state.latestJobs[`${preset.id}:${kind}`] ?? null;
        return jsonResponse({ job, run: null, events: [] });
      }
      if (method === "GET" && tail === "titles") {
        return jsonResponse({
          preset_id: preset.id,
          titles: state.titles[preset.id] ?? [],
        });
      }
    }
    if (pathname.startsWith("/api/vetoes/")) {
      const [, , , mediaType, tmdbId] = pathname.split("/");
      for (const list of Object.values(state.titles)) {
        for (const title of list) {
          if (
            title.media_type === mediaType &&
            title.tmdb_id === Number(tmdbId)
          ) {
            title.veto_kind =
              method === "PUT" ? (body.kind as "seen" | "not_for_me") : null;
          }
        }
      }
      return method === "PUT"
        ? jsonResponse({
            media_type: mediaType,
            tmdb_id: Number(tmdbId),
            kind: body.kind,
          })
        : jsonResponse({ message: "Veto removed." });
    }
    return jsonResponse({ detail: "Not found" }, 404);
  }

  const fetch = async (
    input: RequestInfo | URL,
    init?: RequestInit,
  ): Promise<Response> => {
    const request = input instanceof Request ? input : null;
    const url = new URL(
      request ? request.url : String(input),
      "http://localhost",
    );
    const method = (init?.method ?? request?.method ?? "GET").toUpperCase();
    const raw = request ? await request.clone().text() : init?.body;
    const recorded: RecordedRequest = {
      method,
      pathname: url.pathname,
      search: url.search,
      body: raw ? JSON.parse(String(raw)) : undefined,
    };
    requests.push(recorded);
    return route(recorded);
  };

  return {
    state,
    requests,
    fetch,
    /** Answer some requests differently; checked before the defaults, newest last. */
    override(fn: Override) {
      overrides.push(fn);
    },
    /** Requests matching a method and path. */
    sent(method: string, pathname: string) {
      return requests.filter(
        (r) => r.method === method && r.pathname === pathname,
      );
    },
  };
}

/** A controllable EventSource for `useJobEvents`. */
export class MockEventSource {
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

  emit(type: string, data: unknown) {
    const event = new MessageEvent(type, { data: JSON.stringify(data) });
    for (const listener of this.listeners.get(type) ?? []) {
      listener(event);
    }
  }
}
