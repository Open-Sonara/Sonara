import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RightPanel } from "@/components/layout/right-panel";
import type { Workspace } from "@/lib/api/types";
import { WORKSPACE_KEY } from "@/lib/workspace/use-workspace";
import { DEFAULT_LAYOUT } from "@/lib/workspace/workspace";
import { useUiStore } from "@/stores/ui-store";
import { WorkspaceSync } from "./workspace-sync";

const { api } = vi.hoisted(() => ({ api: { workspace: vi.fn(), patchLayout: vi.fn() } }));
vi.mock("@/lib/api/endpoints", async (original) => ({ ...(await original<object>()), workspaceApi: api }));
vi.mock("@/components/layout/theme-bridge", () => ({ ThemeAreaBackground: () => null }));
vi.mock("@/components/player/queue-list", () => ({ QueueList: () => null }));
vi.mock("@/components/modules/use-extensions", () => ({ useModuleItems: () => [] }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me" } }) }));

const saved = (right: object) => ({ layout: { ...DEFAULT_LAYOUT, right: { ...DEFAULT_LAYOUT.right, ...right } }, panels: {} }) as unknown as Workspace;
let client: QueryClient;
const show = (children: ReactNode = null) =>
  render(
    <QueryClientProvider client={client}>
      <WorkspaceSync />
      {children}
    </QueryClientProvider>,
  );

const realMatchMedia = window.matchMedia;
let width = 1280;
let watchers = new Set<() => void>();
/** The window's width, for the `min-width` and `max-width` queries the panel asks. */
function resize(next: number) {
  width = next;
  for (const tell of [...watchers]) tell();
}
const longerThanItWaitsToSave = () => act(() => new Promise<void>((done) => setTimeout(done, 450)));
const panel = () => {
  const { rightPanelOpen, rightPanelTab } = useUiStore.getState();
  return { open: rightPanelOpen, tab: rightPanelTab };
};

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  width = 1280;
  watchers = new Set();
  window.matchMedia = ((query: string) => {
    const [, kind, px] = /(min|max)-width: (\d+)px/.exec(query) ?? [];
    return {
      get matches() {
        return kind === "min" ? width >= Number(px) : kind === "max" ? width <= Number(px) : false;
      },
      media: query,
      addEventListener: (_: string, tell: () => void) => watchers.add(tell),
      removeEventListener: (_: string, tell: () => void) => watchers.delete(tell),
    };
  }) as unknown as typeof window.matchMedia;
  localStorage.clear();
  api.workspace.mockReset();
  api.patchLayout.mockReset().mockResolvedValue({});
  useUiStore.setState({ rightPanelOpen: false, rightPanelTab: "queue", rightPanelModule: null });
});
afterEach(() => {
  window.matchMedia = realMatchMedia;
});

describe("the side panel and the saved layout", () => {
  it("opens as it was saved, without saving it again", async () => {
    api.workspace.mockResolvedValue(saved({ open: true, view: "history" }));
    show();
    await waitFor(() => expect(panel()).toEqual({ open: true, tab: "history" }));
    await new Promise((done) => setTimeout(done, 450)); // longer than the wait before it saves
    expect(api.patchLayout).not.toHaveBeenCalled();
  });

  it("keeps a panel that was opened before the saved layout was there, and saves that", async () => {
    let answer: (w: Workspace) => void = () => {};
    api.workspace.mockReturnValueOnce(new Promise<Workspace>((done) => (answer = done)));
    api.workspace.mockResolvedValue(saved({ open: true, view: "queue" }));
    show();
    act(() => useUiStore.getState().toggleRightPanel("queue"));
    await act(async () => answer(saved({ open: false, view: "now_playing" })));
    await waitFor(() => expect(api.patchLayout).toHaveBeenCalledWith({ right: { open: true, view: "queue" } }));
    expect(panel()).toEqual({ open: true, tab: "queue" });
  });

  it("takes over what another device changed, and doesn't put its own back", async () => {
    api.workspace.mockResolvedValue(saved({ open: true, view: "history" }));
    show();
    await waitFor(() => expect(panel()).toEqual({ open: true, tab: "history" }));
    act(() => void client.setQueryData(WORKSPACE_KEY, saved({ open: false, view: "queue" })));
    await waitFor(() => expect(panel()).toEqual({ open: false, tab: "queue" }));
    await longerThanItWaitsToSave();
    expect(api.patchLayout).not.toHaveBeenCalled();
  });
});

describe("the side panel on screens it doesn't fit beside the page", () => {
  const sheet = () => screen.queryByRole("dialog", { name: "Side panel" });
  const loaded = () => waitFor(() => expect(client.getQueryData(WORKSPACE_KEY)).toBeTruthy());

  it("stays closed there when it was left open on a big one, until it's asked for", async () => {
    width = 820;
    // Open when this browser was last used, and open in the saved layout.
    useUiStore.setState({ rightPanelOpen: true, rightPanelTab: "queue" });
    api.workspace.mockResolvedValue(saved({ open: true, view: "history" }));
    show(<RightPanel />);
    expect(sheet()).toBeNull();
    await loaded();
    await waitFor(() => expect(panel()).toEqual({ open: false, tab: "history" }));
    expect(sheet()).toBeNull();

    act(() => useUiStore.getState().toggleRightPanel("queue"));
    expect(sheet()).not.toBeNull();
    act(() => useUiStore.getState().closeRightPanel());
    expect(sheet()).toBeNull();
    // The view is remembered; that the panel is open on big screens stays as it was.
    await longerThanItWaitsToSave();
    expect(api.patchLayout).toHaveBeenCalledTimes(1);
    expect(api.patchLayout).toHaveBeenCalledWith({ right: { view: "queue" } });
  });

  it("stays closed when the saved state of this browser is read later", async () => {
    width = 820;
    api.workspace.mockResolvedValue(saved({ open: true, view: "queue" }));
    localStorage.setItem("sonara.ui", JSON.stringify({ state: { rightPanelOpen: true, rightPanelTab: "queue", rightPanelModule: null }, version: 1 }));
    show(<RightPanel />);
    await act(async () => void (await useUiStore.persist.rehydrate()));
    expect(sheet()).toBeNull();
    await loaded();
    expect(panel().open).toBe(false);
    await longerThanItWaitsToSave();
    expect(api.patchLayout).not.toHaveBeenCalled();
  });

  it("keeps what was asked for before the saved layout was there", async () => {
    width = 820;
    let answer: (w: Workspace) => void = () => {};
    api.workspace.mockReturnValueOnce(new Promise<Workspace>((done) => (answer = done)));
    api.workspace.mockResolvedValue(saved({ open: false, view: "queue" }));
    show(<RightPanel />);
    act(() => useUiStore.getState().toggleRightPanel("queue"));
    await act(async () => answer(saved({ open: false, view: "history" })));
    expect(panel()).toEqual({ open: true, tab: "queue" });
    await waitFor(() => expect(api.patchLayout).toHaveBeenCalledWith({ right: { view: "queue" } }));
  });

  it("closes when the window gets narrow or the tablet is turned, and is back when there is room", async () => {
    api.workspace.mockResolvedValue(saved({ open: true, view: "queue" }));
    show(<RightPanel />);
    expect(await screen.findByTestId("right-panel")).toBeInTheDocument();
    act(() => resize(820));
    expect(screen.queryByTestId("right-panel")).toBeNull();
    expect(sheet()).toBeNull();
    act(() => resize(1280));
    expect(screen.getByTestId("right-panel")).toBeInTheDocument();
    await longerThanItWaitsToSave();
    expect(api.patchLayout).not.toHaveBeenCalled();
  });

  it("stays open when there is room again while somebody looks at it", async () => {
    width = 820;
    api.workspace.mockResolvedValue(saved({ open: false, view: "queue" }));
    show(<RightPanel />);
    await loaded();
    act(() => useUiStore.getState().toggleRightPanel("queue"));
    act(() => resize(1280));
    expect(screen.getByTestId("right-panel")).toBeInTheDocument();
    await waitFor(() => expect(api.patchLayout).toHaveBeenCalledWith({ right: { open: true, view: "queue" } }));
  });
});
