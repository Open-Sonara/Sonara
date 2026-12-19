"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import type { RightView, Workspace } from "@/lib/api/types";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { useLayout, WORKSPACE_KEY } from "@/lib/workspace/use-workspace";
import { PANEL_BESIDE } from "@/lib/workspace/workspace";
import { usePlayerStore } from "@/stores/player-store";
import { useUiStore, type RightPanelTab } from "@/stores/ui-store";

const VIEW_TO_TAB: Record<string, RightPanelTab> = { now_playing: "now-playing", queue: "queue", lyrics: "lyrics", video: "video", details: "details", artist: "artist", related: "related", history: "history", module: "module" };
const TAB_TO_VIEW: Record<RightPanelTab, RightView> = { "now-playing": "now_playing", queue: "queue", lyrics: "lyrics", video: "video", details: "details", artist: "artist", related: "related", history: "history", module: "module" };

const panelBeside = () => window.matchMedia(PANEL_BESIDE).matches;
const shownView = (ui: { rightPanelTab: RightPanelTab; rightPanelModule: string | null }) => {
  const view = TAB_TO_VIEW[ui.rightPanelTab];
  return { view, ...(view === "module" ? { module_panel: ui.rightPanelModule } : {}) };
};

/**
 * Keeps the live UI (side panel, full-screen player, density) in step with the server-side layout, both ways.
 *
 * Whether the side panel is open belongs to screens with room for it beside the page. On smaller ones it would cover
 * the page, so it's closed there until somebody asks for it, and opening or closing it isn't saved; its view is.
 */
export function WorkspaceSync() {
  const queryClient = useQueryClient();
  const { layout, update, workspace } = useLayout();
  const ready = useRef(false);
  const changed = useRef(false); // the panel was opened, closed or switched before the saved layout was there
  const wasSheet = useRef(false);
  const beside = useMediaQuery(PANEL_BESIDE);
  const right = workspace.data?.layout.right;

  useEffect(() => {
    if (panelBeside()) return;
    const close = () => useUiStore.setState({ rightPanelOpen: false });
    close();
    return useUiStore.persist.onFinishHydration(close); // as this browser left it: perhaps on a wider window
  }, [beside]);

  useEffect(() => {
    if (!right) return;
    const ui = useUiStore.getState();
    const fits = panelBeside();
    // What somebody just did counts, not what was saved before: it's saved now.
    const openedHere = ui.rightPanelOpen && (fits ? wasSheet.current : !ready.current);
    const asked = changed.current || openedHere;
    changed.current = false;
    ready.current = true;
    wasSheet.current = !fits;
    if (asked) {
      update({ right: { ...(fits ? { open: ui.rightPanelOpen } : {}), ...shownView(ui) } });
      return;
    }
    const tab = VIEW_TO_TAB[right.view] ?? "now-playing";
    const open = fits ? right.open : ui.rightPanelOpen;
    const modulePanel = tab === "module" ? (right.module_panel ?? null) : ui.rightPanelModule;
    if (ui.rightPanelOpen !== open || ui.rightPanelTab !== tab || ui.rightPanelModule !== modulePanel)
      useUiStore.setState({ rightPanelOpen: open, rightPanelTab: tab, rightPanelModule: modulePanel });
  }, [right, update, beside]);

  useEffect(
    () =>
      useUiStore.subscribe((s, prev) => {
        const fits = panelBeside();
        const sameView = s.rightPanelTab === prev.rightPanelTab && s.rightPanelModule === prev.rightPanelModule;
        if (sameView && (!fits || s.rightPanelOpen === prev.rightPanelOpen)) return;
        if (!ready.current) {
          changed.current = true;
          return;
        }
        const server = queryClient.getQueryData<Workspace>(WORKSPACE_KEY)?.layout.right;
        const shown = shownView(s);
        const sameAsSaved = server && server.view === shown.view && (shown.view !== "module" || (server.module_panel ?? null) === s.rightPanelModule);
        if (sameAsSaved && (!fits || server.open === s.rightPanelOpen)) return;
        update({ right: { ...(fits ? { open: s.rightPanelOpen } : {}), ...shown } });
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
