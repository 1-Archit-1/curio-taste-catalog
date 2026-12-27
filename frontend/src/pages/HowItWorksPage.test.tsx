import { cleanup, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "../App";
import { AuthProvider } from "../auth/AuthContext";
import { createFakeApi, makePreset, makeSettings } from "../test/fakeApi";

function renderAt(path: string, api: ReturnType<typeof createFakeApi>) {
  vi.stubGlobal("fetch", api.fetch);
  render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("HowItWorksPage", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("is where a new user lands, with a checklist of what is left", async () => {
    renderAt("/", createFakeApi({ settings: makeSettings({}) }));

    const setup = await screen.findByRole("region", { name: "Get set up" });
    expect(await within(setup).findByText("0 of 4 done")).toBeInTheDocument();
    expect(
      within(setup).getByRole("link", { name: "Taste Sources" }),
    ).toHaveAttribute("href", "/sources");
  });

  it("sends a user who has a preset to Catalogs instead", async () => {
    renderAt("/", createFakeApi({ presets: [makePreset()] }));
    expect(
      await screen.findByRole("heading", { name: "Catalog presets" }),
    ).toBeInTheDocument();
  });
});
