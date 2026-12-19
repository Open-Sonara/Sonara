import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Workspace } from "@/lib/api/types";
import { DEFAULT_LAYOUT } from "@/lib/workspace/workspace";
import { useUiStore } from "@/stores/ui-store";
import { WorkspaceSync } from "./workspace-sync";

const { api } = vi.hoisted(() => ({ api: { workspace: vi.fn(), patchLayout: vi.fn() } }));
vi.mock("@/lib/api/endpoints", async (original) => ({ ...(await original<object>()), workspaceApi: api }));
vi.mock("@/lib/auth/auth-provider", () => ({ useAuth: () => ({ user: { id: "me" } }) }));

const saved = (right: object) => ({ layout: { ...DEFAULT_LAYOUT, right: { ...DEFAULT_LAYOUT.right, ...right } }, panels: {} }) as unknown as Workspace;
const show = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <WorkspaceSync />
    </QueryClientProvider>,
  );
const panel = () => {
  const { rightPanelOpen, rightPanelTab } = useUiStore.getState();
  return { open: rightPanelOpen, tab: rightPanelTab };
};

beforeEach(() => {
  api.workspace.mockReset();
  api.patchLayout.mockReset().mockResolvedValue({});
  useUiStore.setState({ rightPanelOpen: false, rightPanelTab: "queue", rightPanelModule: null });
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
});
