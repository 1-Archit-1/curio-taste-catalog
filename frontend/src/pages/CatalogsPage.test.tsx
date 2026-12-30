import {
  act,
  cleanup,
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
import {
  createFakeApi,
  JOB_ID,
  MockEventSource,
  makeJob,
  makePreset,
  makeSettings,
  makeTitle,
  PRESET_ID,
} from "../test/fakeApi";

function renderCatalogs(api: ReturnType<typeof createFakeApi>) {
  vi.stubGlobal("fetch", api.fetch);
  return render(
    <MemoryRouter initialEntries={["/catalogs"]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

const TMDB_ONLY = makeSettings({
  tmdb: { configured: true, last4: "1234", paused_reason: null },
});

describe("CatalogsPage", () => {
  beforeEach(() => {
    MockEventSource.instances = [];
    vi.stubGlobal("EventSource", MockEventSource);
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("assigns a slot, creates a preset with a prompt, and deletes one after confirming", async () => {
    const user = userEvent.setup();
    const api = createFakeApi({ presets: [makePreset()] });
    renderCatalogs(api);

    await user.selectOptions(
      await screen.findByLabelText("Preset for Curio Movies 2"),
      PRESET_ID,
    );
    expect(
      await screen.findByText("Updated Curio Movies 2."),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "New preset" }));
    const dialog = screen.getByRole("dialog", { name: "New catalog preset" });
    await user.type(within(dialog).getByLabelText("Name"), "Korean Thrillers");
    await user.type(
      within(dialog).getByLabelText("Prompt (optional)"),
      "90s Korean thrillers",
    );
    await user.click(
      within(dialog).getByRole("button", { name: "Create preset" }),
    );
    expect(
      await screen.findByText('Created "Korean Thrillers".'),
    ).toBeInTheDocument();
    expect(api.sent("POST", "/api/presets")[0]?.body).toMatchObject({
      name: "Korean Thrillers",
      media_type: "movie",
      prompt: "90s Korean thrillers",
      refresh_schedule: "weekly",
    });

    // The new preset is selected; delete it.
    await user.click(screen.getByRole("button", { name: "Delete" }));
    const confirm = screen.getByRole("dialog", { name: "Delete preset?" });
    await user.click(
      within(confirm).getByRole("button", { name: "Delete preset" }),
    );
    expect(
      await screen.findByText('Deleted "Korean Thrillers".'),
    ).toBeInTheDocument();
  });

  it("marks a preset title Seen and undoes it", async () => {
    const user = userEvent.setup();
    const api = createFakeApi({
      presets: [makePreset()],
      titles: { [PRESET_ID]: [makeTitle()] },
    });
    renderCatalogs(api);

    const card = (await screen.findByText("The Matrix")).closest<HTMLElement>(
      "[data-title-key]",
    );
    if (!card) throw new Error("title card not found");
    await user.click(within(card).getByRole("button", { name: "Seen" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Marked The Matrix as Seen.",
    );
    await user.click(within(card).getByRole("button", { name: "Undo" }));
    await waitFor(() =>
      expect(
        within(card).getByRole("button", { name: "Seen" }),
      ).toBeInTheDocument(),
    );
    expect(api.sent("DELETE", "/api/vetoes/movie/603")).toHaveLength(1);
  });

  it("shows remaining titles and when an exhausted preset refills again", async () => {
    const user = userEvent.setup();
    const api = createFakeApi({
      presets: [
        makePreset({
          remaining_count: 12,
          exhausted: true,
          exhausted_until: "2026-12-03T12:00:00Z",
        }),
      ],
      titles: { [PRESET_ID]: [makeTitle()] },
    });
    renderCatalogs(api);
    expect(await screen.findByText("1 titles · 12 remaining")).toBeVisible();
    const row = screen.getByRole("button", { pressed: true });
    expect(within(row).getByText("Out of new titles")).toBeInTheDocument();
    expect(
      screen.getByText(/automatic refills wait until Dec 3\./),
    ).toBeInTheDocument();
    // A veto changes what remains, so the presets are read again.
    const before = api.sent("GET", "/api/presets").length;
    await user.click(screen.getByRole("button", { name: "Seen" }));
    await waitFor(() =>
      expect(api.sent("GET", "/api/presets").length).toBeGreaterThan(before),
    );
  });

  it("lets a TMDB-only user regenerate a blank-prompt preset but not write a prompt", async () => {
    const user = userEvent.setup();
    const api = createFakeApi({ presets: [makePreset()], settings: TMDB_ONLY });
    renderCatalogs(api);

    const regenerate = await screen.findByRole("button", {
      name: "Regenerate titles",
    });
    await waitFor(() => expect(regenerate).toBeEnabled());
    await user.click(regenerate);
    await waitFor(() =>
      expect(
        api.sent("POST", `/api/presets/${PRESET_ID}/regenerate`),
      ).toHaveLength(1),
    );

    await user.click(screen.getByRole("button", { name: "New preset" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByLabelText("Prompt (optional)")).toBeDisabled();
    expect(dialog).toHaveTextContent(
      "Add a Gemini key in Settings to write a prompt.",
    );
  });

  it("disables Regenerate without a TMDB key or a recipe, and says why", async () => {
    const api = createFakeApi({
      presets: [makePreset({ prompt: "noir", recipe: null })],
      settings: makeSettings({}),
    });
    renderCatalogs(api);

    expect(
      await screen.findByRole("button", { name: "Regenerate titles" }),
    ).toBeDisabled();
    expect(
      await screen.findByText(/Add a TMDB key in Settings to regenerate\./),
    ).toBeInTheDocument();

    cleanup();
    renderCatalogs(
      createFakeApi({
        presets: [makePreset({ prompt: "noir", recipe: null })],
      }),
    );
    expect(
      await screen.findByText(
        /Curio needs to read this preset's prompt first\./,
      ),
    ).toBeInTheDocument();
  });

  it("follows a compile live and shows the recipe when it finishes", async () => {
    const api = createFakeApi({
      presets: [
        makePreset({
          prompt: "Korean thrillers",
          recipe: null,
          recipe_status: "compiling",
        }),
      ],
      latestJobs: {
        [`${PRESET_ID}:compile`]: makeJob({
          job_kind: "compile",
          status: "running",
        }),
      },
    });
    renderCatalogs(api);

    expect(await screen.findByText("Reading your prompt")).toBeInTheDocument();
    await waitFor(() => expect(MockEventSource.instances).toHaveLength(1));
    expect(MockEventSource.instances[0]?.url).toBe(
      `/api/jobs/${JOB_ID}/events`,
    );

    api.state.presets = [
      makePreset({
        prompt: "Korean thrillers",
        recipe_status: "ready",
        recipe: {
          schema_version: 1,
          prompt_type: "topic",
          soft: { mood_text: "Korean thrillers" },
        },
      }),
    ];
    act(() => {
      MockEventSource.instances[0]?.emit(
        "status",
        makeJob({ job_kind: "compile", status: "succeeded" }),
      );
    });
    expect(await screen.findByText("“Korean thrillers”")).toBeInTheDocument();
    expect(screen.getByText("Ready")).toBeInTheDocument();
  });

  it("asks before a prompt edit replaces hand edits", async () => {
    const user = userEvent.setup();
    const api = createFakeApi({
      presets: [makePreset({ prompt: "noir", recipe_edited: true })],
    });
    renderCatalogs(api);

    await user.click(await screen.findByRole("button", { name: "Edit" }));
    const prompt = screen.getByLabelText("Prompt (optional)");
    await user.clear(prompt);
    await user.type(prompt, "neo-noir");
    await user.click(screen.getByRole("button", { name: "Save" }));

    const confirm = screen.getByRole("dialog", { name: "Replace your edits?" });
    expect(api.sent("PATCH", `/api/presets/${PRESET_ID}`)).toHaveLength(0);
    await user.click(
      within(confirm).getByRole("button", { name: "Change prompt" }),
    );
    await waitFor(() =>
      expect(
        api.sent("PATCH", `/api/presets/${PRESET_ID}`)[0]?.body,
      ).toMatchObject({
        prompt: "neo-noir",
        discard_recipe_edits: true,
      }),
    );
  });

  it("saves the refresh schedule and shows the generation method as coming soon", async () => {
    const user = userEvent.setup();
    const api = createFakeApi({ presets: [makePreset()] });
    renderCatalogs(api);

    expect(await screen.findByText("Refresh: Weekly")).toBeInTheDocument();
    expect(screen.getByText("Generation: Smart")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Edit" }));
    const refresh = screen.getByLabelText("Refresh");
    expect(refresh).toHaveValue("weekly");
    const generationMethod = screen.getByLabelText(/Generation Method:/);
    expect(generationMethod).toBeDisabled();
    expect(generationMethod).toHaveValue("baseline");
    expect(screen.getByRole("option", { name: "Smart" })).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: "Agentic(Smarter)" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Strategy used to generate titles using scheduled runs"),
    ).toBeInTheDocument();
    expect(screen.getByText("Coming soon")).toBeInTheDocument();

    await user.selectOptions(refresh, "daily");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(
        api.sent("PATCH", `/api/presets/${PRESET_ID}`)[0]?.body,
      ).toMatchObject({ refresh_schedule: "daily" }),
    );
    // The placeholder sends nothing.
    expect(
      api.sent("PATCH", `/api/presets/${PRESET_ID}`)[0]?.body,
    ).not.toHaveProperty("automatic_runs");
    expect(await screen.findByText("Refresh: Daily")).toBeInTheDocument();
  });
});
