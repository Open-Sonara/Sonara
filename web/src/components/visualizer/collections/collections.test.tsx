import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { VizCollection, VizCollectionDetail } from "@/lib/viz-app/center/types";
import { vizCapabilities, vizPreset, vizSettingsAnswer } from "@/lib/viz-app/fixtures";
import { VisualizerCenterShell } from "../center-shell";
import { CollectionEditorPage } from "./collection-editor";
import { CollectionsPage } from "./collections-page";

const ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
let params: Record<string, string> = { id: ID };
const { api, center, router, toasts, endpoints } = vi.hoisted(() => ({
  api: { capabilities: vi.fn(), settings: vi.fn(), presets: vi.fn() },
  center: { collections: vi.fn(), collection: vi.fn(), createCollection: vi.fn(), updateCollection: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
  toasts: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
  endpoints: { themes: vi.fn(), devices: vi.fn() },
}));

vi.mock("next/navigation", () => ({ usePathname: () => "/visualizer/collections", useSearchParams: () => new URLSearchParams(), useRouter: () => router, useParams: () => params }));
vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions: ["library.stream"] }), useAuth: () => ({ user: { id: "me" }, features: null }) }));
vi.mock("@/lib/viz-app/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/api")>();
  return { ...actual, vizApi: { ...actual.vizApi, ...api } };
});
vi.mock("@/lib/viz-app/center/api", async (original) => {
  const actual = await original<typeof import("@/lib/viz-app/center/api")>();
  return { ...actual, centerApi: { ...actual.centerApi, ...center } };
});
vi.mock("@/lib/api/endpoints", async (original) => {
  const actual = await original<typeof import("@/lib/api/endpoints")>();
  return { ...actual, themesApi: { ...actual.themesApi, list: endpoints.themes }, devicesApi: { ...actual.devicesApi, list: endpoints.devices } };
});

function page(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <VisualizerCenterShell>{node}</VisualizerCenterShell>
    </QueryClientProvider>,
  );
}
const brief = (ref: string, name: string) => ({ ref, name, category: "abstract", flashing: "none" as const, motion: "low" as const, preview_url: null });

function collection(over: Partial<VizCollectionDetail> = {}): VizCollectionDetail {
  const config = { items: [{ ref: "builtin:aurora", weight: 1 }, { ref: "builtin:minimal", weight: 1 }], order: "sequential" as const, switch: { on: "track" as const, seconds: 120, beats: 64 }, transition: null, devices: [], device_types: [], themes: [] };
  return {
    id: ID,
    name: "Evenings",
    description: "",
    origin: "own",
    mine: true,
    shared_by: null,
    visibility: "private",
    rotation: false,
    count: 2,
    order: config.order,
    switch: config.switch,
    previews: [brief("builtin:aurora", "Aurora"), brief("builtin:minimal", "Minimal")],
    devices: [],
    device_types: [],
    themes: [],
    package: null,
    version: 3,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    config,
    presets: { "builtin:aurora": brief("builtin:aurora", "Aurora"), "builtin:minimal": brief("builtin:minimal", "Minimal") },
    missing: [],
    hidden_from_others: [],
    changes: [],
    ...over,
  };
}
/** As the list answers: without what only one collection's answer has. */
const listed = (c: VizCollectionDetail): VizCollection => {
  const rest: Partial<VizCollectionDetail> = { ...c };
  for (const key of ["config", "presets", "missing", "hidden_from_others", "changes"] as const) delete rest[key];
  return rest as VizCollection;
};
const rows = () => within(screen.getByTestId("viz-collection-items")).getAllByRole("listitem").map((li) => li.dataset.rowKey);

beforeEach(() => {
  params = { id: ID };
  for (const fn of [...Object.values(api), ...Object.values(center), ...Object.values(router), ...Object.values(endpoints), toasts, toasts.success, toasts.error]) fn.mockReset();
  api.settings.mockResolvedValue(vizSettingsAnswer());
  api.capabilities.mockResolvedValue(vizCapabilities());
  api.presets.mockResolvedValue({ items: [vizPreset(), vizPreset({ ref: "builtin:minimal", name: "Minimal" })], next_cursor: null });
  endpoints.themes.mockResolvedValue({ items: [] });
  endpoints.devices.mockResolvedValue({ items: [] });
  center.collection.mockResolvedValue(collection());
});

describe("the collections", () => {
  it("start empty with a way to make one, which opens it", async () => {
    center.collections.mockResolvedValue({ items: [], next_cursor: null });
    center.createCollection.mockResolvedValue(collection({ id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb" }));
    page(<CollectionsPage />);
    expect(await screen.findByText("No collections yet")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("viz-collection-new"));
    await userEvent.type(await screen.findByLabelText("Name"), "  Evenings ");
    await userEvent.click(screen.getByTestId("viz-collection-create"));
    expect(center.createCollection).toHaveBeenCalledWith({ name: "Evenings" });
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/visualizer/collections/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"));
  });

  it("show one's own apart from what others share, and say how each plays", async () => {
    center.collections.mockResolvedValue({ items: [listed(collection({ rotation: true })), listed(collection({ id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc", name: "Kim’s", mine: false, shared_by: "Kim", visibility: "server" }))], next_cursor: null });
    page(<CollectionsPage />);
    const mine = await screen.findByTestId("viz-collections");
    expect(within(mine).getByRole("heading", { name: "Evenings" })).toBeInTheDocument();
    expect(within(mine).getByText("Rotation")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Shared here" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Kim’s" })).toBeInTheDocument();
  });

  it("name the themes they play with, not their ids", async () => {
    endpoints.themes.mockResolvedValue({ items: [{ id: "io.example.dusk", name: "Dusk", enabled: true }] });
    center.collections.mockResolvedValue({ items: [listed(collection({ themes: ["io.example.dusk", "io.example.gone"] }))], next_cursor: null });
    page(<CollectionsPage />);
    const card = await screen.findByTestId("viz-collection");
    await waitFor(() => expect(card).toHaveTextContent("with Dusk or a theme that isn’t installed"));
    expect(card).not.toHaveTextContent("io.example");
  });

  it("aren't offered to make for people who can't", async () => {
    api.capabilities.mockResolvedValue(vizCapabilities({ can_edit: false }));
    center.collections.mockResolvedValue({ items: [], next_cursor: null });
    page(<CollectionsPage />);
    expect(await screen.findByText("No collections yet")).toBeInTheDocument();
    expect(screen.getByText(/Making your own isn’t part of what your account may do\./)).toBeInTheDocument();
    expect(screen.queryByTestId("viz-collection-new")).toBeNull();
    expect(screen.queryByRole("button", { name: "Import" })).toBeNull();
  });
});

describe("a collection", () => {
  it("is put in another order with the keyboard and saved whole, with its version", async () => {
    center.updateCollection.mockImplementation(async (_id, changes) => {
      const saved = collection({ version: 4, config: { ...collection().config, ...changes.config } });
      center.collection.mockResolvedValue(saved); // what the server has now
      return saved;
    });
    page(<CollectionEditorPage />);
    await screen.findByTestId("viz-collection-items");
    expect(rows()).toEqual(["builtin:aurora", "builtin:minimal"]);
    expect(screen.getByTestId("viz-collection-save")).toBeDisabled(); // nothing changed yet
    const first = within(screen.getByTestId("viz-collection-items")).getAllByRole("listitem")[0];
    act(() => first.focus());
    await userEvent.keyboard("{Alt>}{ArrowDown}{/Alt}");
    expect(rows()).toEqual(["builtin:minimal", "builtin:aurora"]);
    expect(screen.getByText("Moved Aurora to place 2 of 2.")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("viz-collection-save"));
    await waitFor(() => expect(center.updateCollection).toHaveBeenCalledTimes(1));
    const [id, changes] = center.updateCollection.mock.calls[0];
    expect(id).toBe(ID);
    expect(changes).toMatchObject({ version: 3, name: "Evenings", rotation: false, config: { items: [{ ref: "builtin:minimal" }, { ref: "builtin:aurora" }], order: "sequential" } });
    await waitFor(() => expect(screen.getByTestId("viz-collection-save")).toBeDisabled());
  });

  it("weighs its presets only when they come up by weight", async () => {
    center.collection.mockResolvedValue(collection({ config: { ...collection().config, order: "weighted" } }));
    page(<CollectionEditorPage />);
    await screen.findByTestId("viz-collection-items");
    await userEvent.click(screen.getByRole("button", { name: "More weight for Aurora, now 1" }));
    expect(screen.getByRole("button", { name: "More weight for Aurora, now 2" })).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("In order"));
    expect(screen.queryByRole("button", { name: /^More weight for/ })).toBeNull();
  });

  it("names presets added from the gallery before it's saved", async () => {
    center.collection.mockResolvedValue(collection({ config: { ...collection().config, items: [{ ref: "builtin:aurora", weight: 1 }] }, presets: { "builtin:aurora": brief("builtin:aurora", "Aurora") } }));
    page(<CollectionEditorPage />);
    await userEvent.click(await screen.findByTestId("viz-collection-add"));
    const picker = await screen.findByTestId("viz-preset-picker");
    await userEvent.click(await within(picker).findByRole("checkbox", { name: "Minimal" }));
    await userEvent.click(within(picker).getByTestId("viz-picker-add"));
    expect(rows()).toEqual(["builtin:aurora", "builtin:minimal"]);
    expect(within(screen.getByTestId("viz-collection-items")).getByRole("link", { name: "Minimal" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "More for Minimal" })).toBeInTheDocument();
  });

  it("says when presets in it are gone, and takes them out", async () => {
    center.collection.mockResolvedValue(
      collection({ config: { ...collection().config, items: [{ ref: "builtin:aurora", weight: 1 }, { ref: "preset:dddddddd-dddd-4ddd-8ddd-dddddddddddd", weight: 1 }] }, missing: ["preset:dddddddd-dddd-4ddd-8ddd-dddddddddddd"] }),
    );
    page(<CollectionEditorPage />);
    expect(await screen.findByText("1 preset in it is gone or no longer shared with you.")).toBeInTheDocument();
    expect(screen.getByText("A preset that’s gone")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Take them out" }));
    expect(rows()).toEqual(["builtin:aurora"]);
  });

  it("says when somebody else changed it meanwhile", async () => {
    center.updateCollection.mockRejectedValue(new ApiError({ status: 409, code: "conflict", message: "No.", details: { reason: "version" } }));
    page(<CollectionEditorPage />);
    await userEvent.type(await screen.findByLabelText("Name"), " too");
    await userEvent.click(screen.getByTestId("viz-collection-save"));
    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith("It was changed somewhere else meanwhile. Reload to see that, then make your change again."));
  });

  it("is only shown to somebody it's shared with", async () => {
    center.collection.mockResolvedValue(collection({ mine: false, shared_by: "Kim", visibility: "server" }));
    page(<CollectionEditorPage />);
    await screen.findByTestId("viz-collection-items");
    expect(screen.getByText(/shared by Kim/)).toBeInTheDocument();
    expect(screen.queryByTestId("viz-collection-save")).toBeNull();
    expect(screen.queryByLabelText("Name")).toBeNull();
    expect(screen.queryByTestId("viz-collection-add")).toBeNull();
    expect(within(screen.getByTestId("viz-collection-items")).getAllByRole("listitem")[0]).not.toHaveAttribute("tabindex");
    expect(screen.getByTestId("viz-collection-rotation-switch")).toBeDisabled();
  });

  it("says that it isn't there, without asking for an address that can't be one", async () => {
    params = { id: "../../x" };
    const first = page(<CollectionEditorPage />);
    expect(await screen.findByRole("heading", { name: "Collection not found" })).toBeInTheDocument();
    expect(center.collection).not.toHaveBeenCalled();
    first.unmount();
    params = { id: ID };
    center.collection.mockRejectedValue(new ApiError({ status: 404, code: "not_found", message: "No.", details: {} }));
    page(<CollectionEditorPage />);
    expect(await screen.findByRole("heading", { name: "Collection not found" })).toBeInTheDocument();
  });
});
