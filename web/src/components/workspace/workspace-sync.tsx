"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import type { RightView, Workspace } from "@/lib/api/types";
import { useLayout, WORKSPACE_KEY } from "@/lib/workspace/use-workspace";
import { usePlayerStore } from "@/stores/player-store";
import { useUiStore, type RightPanelTab } from "@/stores/ui-store";

const VIEW_TO_TAB: Record<string, RightPanelTab> = { now_playing: "now-playing", queue: "queue", lyrics: "lyrics", video: "video", details: "details", artist: "artist", related: "related", history: "history", module: "module" };
const TAB_TO_VIEW: Record<RightPanelTab, RightView> = { "now-playing": "now_playing", queue: "queue", lyrics: "lyrics", video: "video", details: "details", artist: "artist", related: "related", history: "history", module: "module" };

/** Keeps the live UI (side panel, full-screen player, density) in step with the server-side layout, both ways. */
export function WorkspaceSync() {
  const queryClient = useQueryClient();
  const { layout, update, workspace } = useLayout();
  const ready = useRef(false);
  const changed = useRef(false); // the panel was opened, closed or switched before the saved layout was there
  const right = workspace.data?.layout.right;

  useEffect(() => {
    if (!right) return;
    const tab = VIEW_TO_TAB[right.view] ?? "now-playing";
    const ui = useUiStore.getState();
    if (changed.current) {
      // What somebody just did counts, not what was saved before: it's saved now.
      changed.current = false;
      ready.current = true;
      const view = TAB_TO_VIEW[ui.rightPanelTab];
      update({ right: { open: ui.rightPanelOpen, view, ...(view === "module" ? { module_panel: ui.rightPanelModule } : {}) } });
      return;
    }
    const modulePanel = tab === "module" ? (right.module_panel ?? null) : ui.rightPanelModule;
    if (ui.rightPanelOpen !== right.open || ui.rightPanelTab !== tab || ui.rightPanelModule !== modulePanel)
      useUiStore.setState({ rightPanelOpen: right.open, rightPanelTab: tab, rightPanelModule: modulePanel });
    ready.current = true;
  }, [right, update]);

  useEffect(
    () =>
      useUiStore.subscribe((s, prev) => {
        if (s.rightPanelOpen === prev.rightPanelOpen && s.rightPanelTab === prev.rightPanelTab && s.rightPanelModule === prev.rightPanelModule) return;
        if (!ready.current) {
          changed.current = true;
          return;
        }
        const server = queryClient.getQueryData<Workspace>(WORKSPACE_KEY)?.layout.right;
        const view = TAB_TO_VIEW[s.rightPanelTab];
        const modulePanel = view === "module" ? s.rightPanelModule : (server?.module_panel ?? null);
        if (server && server.open === s.rightPanelOpen && server.view === view && (server.module_panel ?? null) === modulePanel) return;
        update({ right: view === "module" ? { open: s.rightPanelOpen, view, module_panel: modulePanel } : { open: s.rightPanelOpen, view } });
      }),
    [queryClient, update],
  );

  useEffect(() => {
    if (layout.player === "fullscreen" && usePlayerStore.getState().queue.length > 0) useUiStore.getState().setFullScreenPlayerOpen(true);
  }, [layout.player]);

  useEffect(() => {
    document.documentElement.dataset.density = layout.density;
  }, [layout.density]);

  return null;
}
