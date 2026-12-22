import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { vizCapabilities, vizPreset, vizSettingsAnswer } from "@/lib/viz-app/fixtures";
import { loadBuiltin } from "@/lib/visualizer/presets/index";
import { VisualizerCenterShell } from "../center-shell";
import { PresetsPage } from "./presets-page";

let search = "";
const { api, center, previews, router, toasts, bin, library, registry } = vi.hoisted(() => ({
  api: { capabilities: vi.fn(), settings: vi.fn(), saveSettings: vi.fn(), presets: vi.fn(), preset: vi.fn(), mark: vi.fn() },
  center: { remove: vi.fn(), check: vi.fn(), importPreset: vi.fn(), uploadImage: vi.fn(), setPreview: vi.fn() },
  previews: { useHub: vi.fn(), hold: vi.fn(), play: vi.fn(), stop: vi.fn(), setControl: vi.fn(), still: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
  toasts: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
  bin: { list: vi.fn(), restore: vi.fn() },
  library: vi.fn(),
  registry: { catalog: vi.fn(), template: vi.fn(), applyTemplate: vi.fn() },
}));

vi.mock("next/navigation", () => ({ usePathname: () => "/visualizer", useSearchParams: () => new URLSearchParams(search), useRouter: () => router }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ features: null }) }));
vi.mock("@/lib/viz-app/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/api")>();
  return { ...actual, vizApi: { ...actual.vizApi, ...api } };
});
vi.mock("@/lib/viz-app/center/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/center/api")>();
  return { ...actual, centerApi: { ...actual.centerApi, ...center } };
});
vi.mock("@/lib/viz-app/center/preview", () => ({ previews, setPreviewSong: vi.fn() }));
vi.mock("@/lib/viz-app/modules", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/modules")>();
  return { ...actual, vizModulesApi: { ...actual.vizModulesApi, list: vi.fn().mockResolvedValue({ importers: [] }) } };
});
vi.mock("@/lib/vault/recycle", () => ({ recycleApi: bin }));
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, workspaceApi: { ...actual.workspaceApi, library }, registryApi: { ...actual.registryApi, ...registry } };
});

function page(node: ReactNode = <PresetsPage />) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <VisualizerCenterShell>{node}</VisualizerCenterShell>
    </QueryClientProvider>,
  );
}
const refusal = (status: number, code: string) => new ApiError({ status, code, message: "No.", details: {} });
const cards = () => screen.getAllByTestId("viz-preset").map((c) => c.getAttribute("data-ref"));
const card = (name: string) => screen.getAllByTestId("viz-preset").find((c) => within(c).queryByRole("heading", { name }))!;
const mine = vizPreset({ ref: "preset:11111111-1111-4111-8111-111111111111", name: "Mine", origin: "own", mine: true, visibility: "private", author: "Me", preview_url: null });

beforeEach(() => {
  search = "";
  for (const fn of [...Object.values(api), ...Object.values(center), ...Object.values(previews), ...Object.values(router), ...Object.values(bin), ...Object.values(registry), library, toasts, toasts.success, toasts.error]) fn.mockReset();
  api.settings.mockResolvedValue(vizSettingsAnswer());
  api.capabilities.mockResolvedValue(vizCapabilities());
  api.presets.mockResolvedValue({ items: [vizPreset(), vizPreset({ ref: "builtin:minimal", name: "Minimal", category: "spectrum", motion: "medium" })], next_cursor: null });
  library.mockResolvedValue({ items: [] });
  registry.catalog.mockResolvedValue({ configured: false, server_version: "1.16.0", themes: [], templates: [] });
  previews.hold.mockReturnValue(() => {});
  previews.play.mockResolvedValue(undefined);
});

describe("the gallery", () => {
  it("shows every preset with its kind, page after page, and rows of one's own only when there are some", async () => {
    api.presets.mockResolvedValueOnce({ items: [vizPreset()], next_cursor: "next" }).mockResolvedValueOnce({ items: [vizPreset({ ref: "preset:44444444-4444-4444-8444-444444444444", name: "Kim’s lines", category: "spectrum", origin: "own", shared_by: "Kim" })], next_cursor: null });
    const first = page();
    expect(await screen.findByRole("heading", { level: 3, name: "All presets" })).toBeInTheDocument();
    expect(api.presets).toHaveBeenLastCalledWith({ limit: 100, cursor: "next" }, expect.anything());
    expect(within(screen.getByTestId("viz-presets")).getAllByTestId("viz-preset").map((c) => c.dataset.ref)).toEqual(["builtin:aurora", "preset:44444444-4444-4444-8444-444444444444"]);
    expect(within(card("Kim’s lines")).getByText(/^Shared by Kim/)).toBeInTheDocument();
    const kinds = screen.getByRole("list", { name: "Kinds of presets" });
    expect(within(kinds).getAllByRole("button").map((b) => b.textContent)).toEqual(["Spectrum: 1", "Abstract: 1"]); // the server's order
    expect(within(screen.getByTestId("viz-shelves")).getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual(["Shared here"]);
    first.unmount();

    api.presets.mockResolvedValue({ items: [vizPreset({ marks: { ...vizPreset().marks, favorite: true } }), mine], next_cursor: null });
    page();
    const shelves = await screen.findByTestId("viz-shelves");
    expect(within(shelves).getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual(["Favorites", "Yours"]);
  });

  it("narrows to a kind from its button", async () => {
    page();
    await screen.findByTestId("viz-presets");
    expect(screen.queryByTestId("viz-shelves")).toBeNull(); // nothing used, liked, made or shared yet
    await userEvent.click(await screen.findByRole("button", { name: /^Spectrum/ }));
    expect(router.push).toHaveBeenCalledWith("/visualizer?category=spectrum", { scroll: false });
  });

  it("shows what fits a search and filters, says how many, and how to get back", async () => {
    search = "q=minim&motion=medium";
    const first = page();
    expect(await screen.findByTestId("viz-found")).toHaveTextContent("1 preset");
    expect(cards()).toEqual(["builtin:minimal"]);
    await userEvent.click(screen.getByRole("button", { name: /^Remove the filter: / }));
    expect(router.push).toHaveBeenLastCalledWith("/visualizer?q=minim", { scroll: false });
    first.unmount();

    search = "q=nothing+like+this";
    page();
    expect(await screen.findByText("Nothing fits")).toBeInTheDocument();
    expect(screen.getByText("No preset fits “nothing like this” with these filters.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show all presets" }));
    expect(router.push).toHaveBeenLastCalledWith("/visualizer", { scroll: false });
  });

  it("makes favorites at once, and keeps them when the server refuses to take one back", async () => {
    page();
    const button = await screen.findByRole("button", { name: "Favorite: Aurora" });
    expect(button).toHaveAttribute("aria-pressed", "false");
    api.mark.mockResolvedValue(vizPreset({ marks: { ...vizPreset().marks, favorite: true } }));
    await userEvent.click(button);
    expect(api.mark).toHaveBeenCalledWith("builtin:aurora", { favorite: true });
    await waitFor(() => expect(within(card("Aurora")).getByRole("button", { name: "Favorite: Aurora" })).toHaveAttribute("aria-pressed", "true"));
    api.mark.mockRejectedValue(refusal(429, "rate_limited"));
    await userEvent.click(within(card("Aurora")).getByRole("button", { name: "Favorite: Aurora" }));
    await waitFor(() => expect(api.mark).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(within(card("Aurora")).getByRole("button", { name: "Favorite: Aurora" })).toHaveAttribute("aria-pressed", "true"));
  });

  it("shows the one somebody opened first, or says that it's gone", async () => {
    search = "preset=builtin%3Aminimal";
    api.preset.mockResolvedValue(vizPreset({ ref: "builtin:minimal", name: "Minimal" }));
    const first = page();
    expect(await screen.findByRole("heading", { name: "The preset you opened" })).toBeInTheDocument();
    await waitFor(() => expect(cards()).toEqual(["builtin:minimal", "builtin:aurora", "builtin:minimal"]));
    expect(api.preset).not.toHaveBeenCalled(); // it's in the list already
    first.unmount();
    search = "preset=preset%3A22222222-2222-4222-8222-222222222222";
    api.preset.mockRejectedValue(refusal(404, "not_found"));
    page();
    expect(await screen.findByText("It isn’t there any more, or nobody shares it with you.")).toBeInTheDocument();
  });

  it("doesn't ask for an address that can't be a preset", async () => {
    search = "preset=../../admin";
    page();
    await screen.findByTestId("viz-presets");
    expect(api.preset).not.toHaveBeenCalled();
    expect(screen.queryByTestId("viz-opened")).toBeNull();
  });

  it("opens a preset with a click while the player can't start one", async () => {
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Aurora" }));
    const dialog = await screen.findByTestId("viz-preset-dialog");
    expect(within(dialog).getByRole("heading", { name: "Aurora" })).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Start" })).toBeNull();
  });
});

describe("a preset's menu", () => {
  it("offers to delete only one's own, and brings it back from the recycle bin", async () => {
    api.presets.mockResolvedValue({ items: [vizPreset(), mine], next_cursor: null });
    page();
    await userEvent.click(within(await screen.findByTestId("viz-presets")).getByRole("button", { name: "More for Aurora" }));
    let menu = await screen.findByRole("menu");
    expect(within(menu).queryByRole("menuitem", { name: "Delete" })).toBeNull();
    expect(within(menu).getByRole("menuitem", { name: "Duplicate" })).toBeInTheDocument();
    expect(within(menu).queryByRole("menuitem", { name: "Share on this server" })).toBeNull();
    await userEvent.keyboard("{Escape}");

    await userEvent.click(within(screen.getByTestId("viz-presets")).getByRole("button", { name: "More for Mine" }));
    menu = await screen.findByRole("menu");
    expect(within(menu).getByRole("menuitem", { name: "Share on this server" })).toBeInTheDocument();
    center.remove.mockResolvedValue(undefined);
    api.presets.mockResolvedValue({ items: [vizPreset()], next_cursor: null });
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Delete" }));
    expect(center.remove).toHaveBeenCalledWith(mine.ref);
    await waitFor(() => expect(toasts).toHaveBeenCalledWith("Moved “Mine” to the recycle bin.", expect.objectContaining({ action: expect.objectContaining({ label: "Undo" }) })));
    expect(within(screen.getByTestId("viz-presets")).queryByRole("heading", { name: "Mine" })).toBeNull();

    bin.list.mockResolvedValue({ items: [{ id: "bin-1", entity_id: "11111111-1111-4111-8111-111111111111" }] });
    bin.restore.mockResolvedValue(undefined);
    (toasts.mock.calls[0][1] as { action: { onClick: () => void } }).action.onClick();
    await waitFor(() => expect(bin.restore).toHaveBeenCalledWith("bin-1"));
    expect(bin.list).toHaveBeenCalledWith(expect.objectContaining({ entity_type: "visualizer_preset", state: "trashed" }));
  });
});

describe("the live preview", () => {
  it("loads nothing until somebody rests on a card, then plays there", async () => {
    page();
    const aurora = (await screen.findAllByTestId("viz-preset")).find((c) => c.dataset.ref === "builtin:aurora")!;
    expect(previews.play).not.toHaveBeenCalled();
    await userEvent.hover(aurora);
    await waitFor(() => expect(previews.play).toHaveBeenCalledTimes(1), { timeout: 2000 });
    expect(previews.play.mock.calls[0][0]).toMatchObject({ ref: "builtin:aurora", deliberate: false });
    await userEvent.unhover(aurora);
    expect(previews.stop).toHaveBeenCalled();
  });

  it("doesn't start by itself for a preset that flashes strongly, only from its menu", async () => {
    api.presets.mockResolvedValue({ items: [vizPreset({ flashing: "strong" })], next_cursor: null });
    page();
    const aurora = await screen.findByTestId("viz-preset");
    await userEvent.hover(aurora);
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(previews.play).not.toHaveBeenCalled();
    await userEvent.click(within(aurora).getByRole("button", { name: "More for Aurora" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Preview" }));
    await waitFor(() => expect(previews.play).toHaveBeenCalledWith(expect.objectContaining({ ref: "builtin:aurora", deliberate: true })));
  });
});

describe("importing", () => {
  it("says what a pasted preset is before anything is kept, then keeps it with the person's words", async () => {
    const doc = await loadBuiltin("minimal");
    center.check.mockResolvedValue({ name: "Minimal", description: "", author: "Ana", license: "", category: "spectrum", tags: [], flashing: "mild", motion: "medium", requirements: { ...vizPreset().requirements, code: false }, notes: [{ code: "x", message: "It reacts to the bass only." }] });
    center.importPreset.mockResolvedValue({ preset: { ref: "preset:33333333-3333-4333-8333-333333333333", version: 1 }, notes: [] });
    page();
    await userEvent.click(await screen.findByTestId("viz-import-open"));
    const dialog = await screen.findByTestId("viz-import");
    expect(within(dialog).getByTestId("viz-import-save")).toBeDisabled();
    await userEvent.click(within(dialog).getByTestId("viz-import-paste"));
    await userEvent.paste(JSON.stringify({ ...doc, meta: { ...doc!.meta, name: "Lines", author: "Ana", license: "" } }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Read it" }));
    const item = await within(dialog).findByTestId("viz-import-item");
    expect(within(item).getByText("May flash a little")).toBeInTheDocument();
    expect(within(item).getByText("It reacts to the bass only.")).toBeInTheDocument();
    expect(within(item).getByText(/No license given/)).toBeInTheDocument();
    expect(center.importPreset).not.toHaveBeenCalled();

    const name = within(item).getByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "Thin lines");
    await userEvent.click(within(item).getByRole("checkbox"));
    await userEvent.click(within(dialog).getByTestId("viz-import-save"));
    await waitFor(() => expect(center.importPreset).toHaveBeenCalledTimes(1));
    expect(center.importPreset.mock.calls[0][0]).toMatchObject({ name: "Thin lines", document: { meta: { name: "Thin lines", author: "Ana" } } });
    expect(await within(dialog).findByRole("link", { name: "Show it" })).toHaveAttribute("href", expect.stringContaining("preset%3A33333333"));
    expect(previews.still).not.toHaveBeenCalled(); // no still picture, the person said
  });

  it("says plainly what it can't read, and keeps nothing", async () => {
    page();
    await userEvent.click(await screen.findByTestId("viz-import-open"));
    const dialog = await screen.findByTestId("viz-import");
    await userEvent.click(within(dialog).getByTestId("viz-import-paste"));
    await userEvent.paste(JSON.stringify({ format: "sonara.visualizer.preset", version: 99 }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Read it" }));
    expect(await within(dialog).findByTestId("viz-import-error")).toBeInTheDocument();
    expect(within(dialog).queryByTestId("viz-import-save")).toBeNull(); // there's nothing to add
    expect(within(dialog).getByRole("button", { name: "Done" })).toBeInTheDocument();
    expect(center.check).not.toHaveBeenCalled();
  });

  it("isn't offered to people who can't add presets", async () => {
    api.capabilities.mockResolvedValue(vizCapabilities({ can_edit: false }));
    page();
    await screen.findByTestId("viz-presets");
    expect(screen.queryByTestId("viz-import-open")).toBeNull();
    expect(screen.queryByTestId("viz-new-preset")).toBeNull();
  });

  it("offers a new preset in the editor to people who can add presets", async () => {
    page();
    expect(await screen.findByTestId("viz-new-preset")).toHaveAttribute("href", "/visualizer/edit/new");
  });
});

describe("the community's presets", () => {
  const release = { version: "1.2.0", manifest_url: "https://registry.example/dusk.json", manifest_sha256: "ab", manifest_signature: "sig", released_at: "2026-11-01T00:00:00Z", notes: null, changelog_url: null, sonara_api_version: "1", minimum_sonara_version: null, maximum_sonara_version: null, image: null, image_digest: null, problems: [] };
  const dusk = { id: "io.example.dusk", name: "Dusk", description: "Slow colors.", author: "Ana", license: "MIT", official: false, directory: "registry", kind: "visualizer_preset", categories: [], tags: ["calm"], repository: null, documentation: null, homepage: null, security_review: null, releases: [release], latest: "1.2.0", latest_compatible: "1.2.0", compatible: true, installed_version: null, installed_status: null, update_available: null, visualizer: { category: "abstract", flashing: "none", motion: "low" } };

  it("aren't asked for or shown when the server has no directory", async () => {
    page();
    await screen.findByTestId("viz-presets");
    expect(screen.queryByTestId("viz-community")).toBeNull();
  });

  it("show their facts before anything is installed, play only when asked, and install the chosen version", async () => {
    registry.catalog.mockResolvedValue({ configured: true, server_version: "1.16.0", themes: [], templates: [dusk, { ...dusk, id: "io.example.layout", kind: "layout" }] });
    registry.template.mockResolvedValue({ id: dusk.id, kind: dusk.kind, name: "Dusk", version: "1.2.0", author: "Ana", license: "MIT", description: "Slow colors.", content: { format: "sonara.visualizer.preset" }, official: false, can_apply: true, manifest_sha256: "ab", visualizer: { flashing: "mild", motion: "low", requirements: { backends: ["webgl2"], cost: 30, code: true, images: 0, sources: [], groups: [] }, presets: [], builtin: [], device_types: [], notes: [] } });
    registry.applyTemplate.mockResolvedValue({ kind: dusk.kind, name: "Dusk", preset_ref: "preset:55555555-5555-4555-8555-555555555555" });
    page();
    const row = await screen.findByTestId("viz-community");
    expect(within(row).getAllByRole("heading").map((h) => h.textContent)).toEqual(["From the community", "Dusk"]); // only what's for the Visualizer
    await userEvent.click(within(row).getByRole("button", { name: "Dusk" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("May flash a little")).toBeInTheDocument();
    expect(within(dialog).getByText("It has shader code of its own.")).toBeInTheDocument();
    expect(registry.template).toHaveBeenCalledWith(dusk.id, "1.2.0");
    expect(previews.play).not.toHaveBeenCalled(); // its code runs only when somebody asks
    await userEvent.click(within(dialog).getByTestId("viz-community-install"));
    expect(registry.applyTemplate).toHaveBeenCalledWith(dusk.id, { version: "1.2.0" });
    expect(await within(dialog).findByRole("link", { name: "Show it" })).toHaveAttribute("href", expect.stringContaining("preset%3A55555555"));
  });
});
