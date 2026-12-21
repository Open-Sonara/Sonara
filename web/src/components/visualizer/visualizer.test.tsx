import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { vizCapabilities, vizPreset, vizServerSettings, vizSettingsAnswer } from "@/lib/viz-app/fixtures";
import { visibleVizPages } from "@/lib/viz-app/nav";
import { VisualizerCenterShell } from "./center-shell";
import { PresetsPage } from "./presets/presets-page";
import { VisualizerServerSettingsPage } from "./settings/server-settings";

let permissions = ["library.stream"];
let pathname = "/visualizer";
let search = "";
const { api, groups } = vi.hoisted(() => ({
  api: { capabilities: vi.fn(), settings: vi.fn(), saveSettings: vi.fn(), presets: vi.fn(), preset: vi.fn(), mark: vi.fn() },
  groups: { get: vi.fn(), put: vi.fn() },
}));

vi.mock("next/navigation", () => ({ usePathname: () => pathname, useSearchParams: () => new URLSearchParams(search) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/viz-app/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/api")>();
  return { ...actual, vizApi: { ...actual.vizApi, ...api } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, settingsApi: { ...actual.settingsApi, ...groups } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  return { client, ...render(<QueryClientProvider client={client}>{node}</QueryClientProvider>) };
}
const page = () =>
  wrap(
    <VisualizerCenterShell>
      <PresetsPage />
    </VisualizerCenterShell>,
  );
const refusal = (status: number, code: string, details: Record<string, unknown> = {}) => new ApiError({ status, code, message: "No.", details });
const cards = () => screen.getAllByTestId("viz-preset").map((c) => c.getAttribute("data-ref"));

beforeEach(() => {
  permissions = ["library.stream"];
  pathname = "/visualizer";
  search = "";
  for (const fn of [...Object.values(api), ...Object.values(groups)]) fn.mockReset();
  api.settings.mockResolvedValue(vizSettingsAnswer());
  api.capabilities.mockResolvedValue(vizCapabilities());
  api.presets.mockResolvedValue({ items: [vizPreset(), vizPreset({ ref: "builtin:minimal", name: "Minimal", category: "spectrum" })], next_cursor: null });
});

describe("the center", () => {
  it("lists only pages that work, and no list when there is only one", async () => {
    page();
    expect(screen.getByRole("heading", { level: 1, name: "Visualizer" })).toBeInTheDocument();
    await screen.findByTestId("viz-presets");
    const listed = visibleVizPages({ permissions: permissions as never }, vizCapabilities()).map((p) => p.label);
    const nav = screen.queryByRole("navigation", { name: "Visualizer" });
    if (listed.length < 2) expect(nav).toBeNull();
    else expect(new Set(within(nav!).getAllByRole("link").map((l) => l.textContent))).toEqual(new Set(listed));
  });

  it("isn't there for people who can't play music, and nothing is asked for", () => {
    permissions = ["library.view"];
    page();
    expect(screen.getByText("The visualizer isn’t available for your account")).toBeInTheDocument();
    expect(api.settings).not.toHaveBeenCalled();
  });

  it("says that you turned it off, and turns it on", async () => {
    api.settings.mockResolvedValue(vizSettingsAnswer({ enabled: false }));
    const { client } = page();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    expect(await screen.findByText("You turned the visualizer off")).toBeInTheDocument();
    expect(api.presets).not.toHaveBeenCalled();
    expect(api.capabilities).not.toHaveBeenCalled(); // it would be refused
    api.settings.mockResolvedValue(vizSettingsAnswer());
    api.saveSettings.mockResolvedValue(vizSettingsAnswer());
    await userEvent.click(screen.getByTestId("viz-turn-on"));
    expect(api.saveSettings).toHaveBeenCalledWith({ enabled: true });
    expect(await screen.findByTestId("viz-presets")).toBeInTheDocument();
    expect(invalidate).toHaveBeenCalledWith({ queryKey: queryKeys.me, exact: true }); // the menu shows it again
  });

  it("says that it's off for everyone, with the way there for administrators only", async () => {
    api.settings.mockResolvedValue(vizSettingsAnswer({ enabled: false }, false));
    const first = page();
    expect(await screen.findByText("The visualizer is turned off on this server")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open the server’s settings" })).toBeNull();
    expect(screen.queryByTestId("viz-turn-on")).toBeNull(); // one's own switch would change nothing
    first.unmount();
    permissions = ["library.stream", "system.manage"];
    page();
    expect(await screen.findByRole("link", { name: "Open the server’s settings" })).toHaveAttribute("href", "/settings/visualizer");
  });

  it("offers to try again when it can't be loaded", async () => {
    api.settings.mockRejectedValue(refusal(500, "internal_error"));
    page();
    expect(await screen.findByText("Couldn’t load the visualizer", undefined, { timeout: 8000 })).toBeInTheDocument();
    api.settings.mockResolvedValue(vizSettingsAnswer());
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("viz-presets")).toBeInTheDocument();
  }, 15_000);
});

describe("the presets", () => {
  it("are shown with their kind's name, page by page", async () => {
    api.presets.mockResolvedValueOnce({ items: [vizPreset()], next_cursor: "next" }).mockResolvedValueOnce({ items: [vizPreset({ ref: "preset:1", name: "Mine", shared_by: "Kim", preview_url: null })], next_cursor: null });
    page();
    expect(await screen.findByRole("heading", { level: 3, name: "Aurora" })).toBeInTheDocument();
    expect(await screen.findByText("Abstract")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText("Abstract · Shared by Kim")).toBeInTheDocument();
    expect(api.presets).toHaveBeenLastCalledWith({ cursor: "next" }, expect.anything());
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("become favorites at once, and don't when the server refuses", async () => {
    page();
    const button = await screen.findByRole("button", { name: "Add to favorites: Aurora" });
    expect(button).toHaveAttribute("aria-pressed", "false");
    api.mark.mockResolvedValue(vizPreset({ marks: { ...vizPreset().marks, favorite: true } }));
    await userEvent.click(button);
    expect(api.mark).toHaveBeenCalledWith("builtin:aurora", { favorite: true });
    expect(await screen.findByRole("button", { name: "Remove from favorites: Aurora" })).toHaveAttribute("aria-pressed", "true");
    api.mark.mockRejectedValue(refusal(429, "rate_limited"));
    await userEvent.click(screen.getByRole("button", { name: "Remove from favorites: Aurora" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Remove from favorites: Aurora" })).toHaveAttribute("aria-pressed", "true"));
  });

  it("show the one somebody opened first, or say that it's gone", async () => {
    search = "preset=builtin%3Aminimal";
    api.preset.mockResolvedValue(vizPreset({ ref: "builtin:minimal", name: "Minimal" }));
    const first = page();
    expect(await screen.findByRole("heading", { name: "The preset you opened" })).toBeInTheDocument();
    await waitFor(() => expect(cards()).toEqual(["builtin:minimal", "builtin:aurora", "builtin:minimal"]));
    first.unmount();
    api.preset.mockRejectedValue(refusal(404, "not_found"));
    page();
    expect(await screen.findByText("It isn’t there any more, or nobody shares it with you.")).toBeInTheDocument();
  });

  it("aren't asked for by an address that can't be one", async () => {
    search = "preset=../../admin";
    page();
    await screen.findByTestId("viz-presets");
    expect(api.preset).not.toHaveBeenCalled();
    expect(screen.queryByTestId("viz-opened")).toBeNull();
  });
});

describe("the server's settings", () => {
  it("offer what works on this build, and are saved together", async () => {
    groups.get.mockResolvedValue(vizServerSettings());
    groups.put.mockImplementation(async (_: string, body: unknown) => body);
    wrap(<VisualizerServerSettingsPage />);
    const presets = await screen.findByRole("textbox", { name: "Presets" });
    expect(screen.getByTestId("viz-server-save")).toBeDisabled();
    await userEvent.clear(presets);
    await userEvent.type(presets, "0");
    await userEvent.click(screen.getByTestId("viz-server-save"));
    expect(await screen.findByText("Enter a whole number from 1 to 10,000.")).toBeInTheDocument();
    expect(groups.put).not.toHaveBeenCalled();
    await userEvent.clear(presets);
    await userEvent.type(presets, "50");
    await userEvent.click(screen.getByRole("switch", { name: "Visualizer" }));
    await userEvent.click(screen.getByTestId("viz-server-save"));
    await waitFor(() => expect(groups.put).toHaveBeenCalledWith("visualizer", vizServerSettings({ enabled: false, max_presets: 50 })));
  });
});
