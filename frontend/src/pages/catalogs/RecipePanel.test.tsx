import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { components } from "../../api/schema";
import { createFakeApi, makePreset, PRESET_ID } from "../../test/fakeApi";
import { RecipePanel } from "./RecipePanel";

type Recipe = components["schemas"]["Recipe"];

const RECIPE: Recipe = {
  schema_version: 1,
  prompt_type: "mixed",
  seeds: [
    {
      query: "Heat",
      match: { media_type: "movie", tmdb_id: 949, name: "Heat", year: 1995 },
      alternatives: [
        { media_type: "movie", tmdb_id: 111, name: "Heat", year: 1986 },
      ],
    },
  ],
  hard: {
    required_genres: [{ id: 53, name: "Thriller" }],
    excluded_genres: [{ id: 27, name: "Horror" }],
    year_from: 1990,
    year_to: 1999,
    original_language: "ko",
    max_popularity: 15,
    min_vote_count: 50,
  },
  soft: { mood_text: "rain-soaked noir" },
  warnings: [{ kind: "keyword", name: "gen z satire" }],
};

function renderPanel() {
  const api = createFakeApi({
    presets: [
      makePreset({ prompt: "90s Korean noir like Heat", recipe: RECIPE }),
    ],
  });
  vi.stubGlobal("fetch", api.fetch);
  const onPresetChange = vi.fn();
  render(
    <MemoryRouter>
      <RecipePanel
        preset={api.state.presets[0] ?? makePreset()}
        promptBlocked={null}
        onPresetChange={onPresetChange}
        onRefresh={() => undefined}
      />
    </MemoryRouter>,
  );
  const savedRecipe = () =>
    api.sent("PUT", `/api/presets/${PRESET_ID}/recipe`).at(-1)?.body as Recipe;
  return { api, onPresetChange, savedRecipe };
}

describe("RecipePanel", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("shows the recipe in plain words", () => {
    renderPanel();
    const panel = screen.getByRole("region", {
      name: "How Curio read your prompt",
    });
    for (const text of [
      "Mixed",
      "Heat (1995)",
      "Thriller",
      "1990–1999",
      "Korean",
      "Lesser known",
      "Horror",
      "“rain-soaked noir”",
      "“gen z satire” (skipped)",
    ]) {
      expect(within(panel).getByText(text)).toBeInTheDocument();
    }
  });

  it("saves a removed rule and a swapped seed as hand edits", async () => {
    const user = userEvent.setup();
    const { onPresetChange, savedRecipe } = renderPanel();

    await user.click(screen.getByRole("button", { name: "Remove Horror" }));
    await waitFor(() => expect(onPresetChange).toHaveBeenCalledTimes(1));
    expect(savedRecipe().hard?.excluded_genres).toEqual([]);
    expect(onPresetChange.mock.calls[0]?.[0].recipe_edited).toBe(true);

    await user.click(screen.getByRole("button", { name: "Not this one?" }));
    await user.click(screen.getByRole("button", { name: "Use Heat (1986)" }));
    await waitFor(() => expect(onPresetChange).toHaveBeenCalledTimes(2));
    expect(savedRecipe().seeds?.[0]?.match.tmdb_id).toBe(111);
    expect(savedRecipe().seeds?.[0]?.alternatives?.[0]?.tmdb_id).toBe(949);
  });

  it("edits years, popularity and genres in the editor", async () => {
    const user = userEvent.setup();
    const { savedRecipe } = renderPanel();

    await user.click(screen.getByRole("button", { name: "Edit rules" }));
    const editor = screen.getByRole("dialog");
    await user.clear(within(editor).getByLabelText("To year"));
    await user.type(within(editor).getByLabelText("To year"), "2005");
    await user.selectOptions(
      within(editor).getByLabelText("Popularity"),
      "obscure",
    );
    await user.click(
      within(editor).getByRole("button", { name: "Crime: Prefer" }),
    );
    await user.click(
      within(editor).getByRole("button", { name: "Save changes" }),
    );

    await waitFor(() => expect(savedRecipe()).toBeDefined());
    expect(savedRecipe().hard).toMatchObject({
      year_from: 1990,
      year_to: 2005,
      max_popularity: 5,
      min_vote_count: 20,
    });
    expect(savedRecipe().soft?.genres).toEqual([{ id: 80, name: "Crime" }]);
  });
});
