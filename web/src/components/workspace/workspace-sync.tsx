"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import type { RightView, Workspace } from "@/lib/api/types";
import { useLayout, WORKSPACE_KEY } from "@/lib/workspace/use-workspace";
import { usePlayerStore } from "@/stores/player-store";
import { useUiStore, type RightPanelTab } from "@/stores/ui-store";

const VIEW_TO_TAB: Record<string, RightPanelTab> = { now_playing: "now-playing", queue: "queue", lyrics: "lyrics", video: "video", details: "details", artist: "artist", related: "related", history: "history" };
const TAB_TO_VIEW: Record<RightPanelTab, RightView> = { "now-playing": "now_playing", queue: "queue", lyrics: "lyrics", video: "video", details: "details", artist: "artist", related: "related", history: "history" };

/** Keeps the live UI (side panel, full-screen player, density) in step with the server-side layout, both ways. */
export function WorkspaceSync() {
  const queryClient = useQueryClient();
  const { layout, update, workspace } = useLayout();
  const ready = useRef(false);
  const right = workspace.data?.layout.right;

  useEffect(() => {
    if (!right) return;
    const tab = VIEW_TO_TAB[right.view] ?? "now-playing";
    const ui = useUiStore.getState();
    if (ui.rightPanelOpen !== right.open || ui.rightPanelTab !== tab) useUiStore.setState({ rightPanelOpen: right.open, rightPanelTab: tab });
    ready.current = true;
  }, [right]);

  useEffect(
    () =>
      useUiStore.subscribe((s, prev) => {
        if (!ready.current || (s.rightPanelOpen === prev.rightPanelOpen && s.rightPanelTab === prev.rightPanelTab)) return;
        const server = queryClient.getQueryData<Workspace>(WORKSPACE_KEY)?.layout.right;
        const view = TAB_TO_VIEW[s.rightPanelTab];
        if (server && server.open === s.rightPanelOpen && server.view === view) return;
        update({ right: { open: s.rightPanelOpen, view } });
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
