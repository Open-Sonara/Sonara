"use client";

import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { FullScreenPlayer } from "@/components/player/full-screen-player";
import { MiniPlayer } from "@/components/player/mini-player";
import { PlayerBar } from "@/components/player/player-bar";
import { QueueSync } from "@/components/player/queue-sync";
import { ConnectBridge } from "@/components/connect/connect-bridge";
import { VisualizerLiveBridge } from "@/components/visualizer/live-bridge";
import { VizPlayerBridge } from "@/components/visualizer/player/viz-bridge";
import { DesktopIntegration } from "@/components/desktop/desktop-integration";
import { usePlayerShortcuts } from "@/components/player/use-player-shortcuts";
import { AutoplayContinuation, RadioContinuation } from "@/components/discovery/radio";
import { LyricsPrefsSync } from "@/components/player/use-lyrics-prefs";
import { LyricsChangeHost } from "@/components/lyrics/lyrics-change";
import { MetadataDialogs } from "@/components/metadata/metadata-dialogs";
import { EqualizerDialog } from "@/components/equalizer/equalizer-dialog";
import { PlaylistDialogs } from "@/components/playlists/playlist-dialogs";
import { StorageDialogs } from "@/components/storage/storage-menu";
import { MobileTabBar } from "./mobile-tab-bar";
import { RightPanel } from "./right-panel";
import { LibrarySidebar } from "@/components/workspace/library-sidebar";
import { SimpleSidebar } from "@/components/workspace/simple-sidebar";
import { WorkspaceTopBar } from "@/components/workspace/top-bar";
import { WorkspaceSync } from "@/components/workspace/workspace-sync";
import { useLayout } from "@/lib/workspace/use-workspace";
import { sidebarStyle } from "@/lib/workspace/workspace";
import { MaintenanceBanner, MaintenanceGate } from "./maintenance";
import { DemoBanner } from "@/components/demo/demo-banner";
import { RecoveryModeBanner } from "@/components/vault/recovery/recovery-mode";
import { OfflineBanner, OfflineManager } from "@/components/offline/offline";
import { NowPlayingAnnouncer } from "@/components/player/now-playing-info";
import { QueueFreshness } from "@/components/player/queue-freshness";
import { RealtimeBridge } from "./realtime-bridge";
import { VideoStage } from "@/components/videos/video-stage";
import { VersionsBridge } from "@/components/versions/versions";
import { ModuleActionHost } from "@/components/modules/module-actions";
import { BackgroundComponent } from "@/components/modules/component-targets";
import { ThemeBackdrop, ThemeBridge } from "./theme-bridge";

/**
 * Signed-in layout (the workspace). Desktop: the global top bar, the sidebar on the left (Your Library, or the simple
 * style with the main pages and a plain list of playlists), the page, an optional
 * right panel and the player bar along the bottom. Phones (< 768px): the top bar, the page, the mini-player and a
 * bottom tab bar.
 */
export function AppShell({ children }: { children: ReactNode }) {
  return (
    <MaintenanceGate>
      <Shell>{children}</Shell>
    </MaintenanceGate>
  );
}

/** Pages that use the whole width of the main area instead of the reading column: the workflow editor's canvas. */
export function isWidePage(pathname: string): boolean {
  return /^\/flow\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(pathname) || /^\/visualizer\/edit\/[^/]+$/.test(pathname);
}

function Shell({ children }: { children: ReactNode }) {
  usePlayerShortcuts();
  const wide = isWidePage(usePathname() ?? "");
  // Phones get Your Library as its own view (the Library tab), not a hidden copy of the sidebar.
  const desktop = useMediaQuery("(min-width: 768px)");
  const { layout } = useLayout();
  return (
    <div className="flex h-dvh flex-col overflow-hidden pt-safe">
      <MaintenanceBanner />
      <DemoBanner />
      <RecoveryModeBanner />
      <OfflineBanner />
      <OfflineManager />
      <RealtimeBridge />
      <WorkspaceSync />
      <VersionsBridge />
      <ThemeBridge />
      <ModuleActionHost />
      <VideoStage />
      <NowPlayingAnnouncer />
      <a
        href="#main"
        className="sr-only z-50 rounded-md bg-brand px-3 py-2 text-sm font-medium text-brand-foreground focus:not-sr-only focus:fixed focus:left-3 focus:top-3"
      >
        Skip to content
      </a>
      <WorkspaceTopBar />
      {/* data-app-body: the theme's page background (gradient, glow) spans the sidebar, the page and the panel. */}
      <div className="flex min-h-0 flex-1" data-app-body>
        {desktop && (sidebarStyle(layout) === "simple" ? <SimpleSidebar /> : <LibrarySidebar />)}
        <div className="relative flex min-w-0 flex-1">
          {/* Behind the page and fixed to it: a cover/contain/tile background image and a background component. */}
          <ThemeBackdrop />
          <BackgroundComponent />
          <main
            id="main"
            tabIndex={-1}
            className="scrollbar-thin relative min-w-0 flex-1 overflow-y-auto overflow-x-hidden bg-[radial-gradient(ellipse_110%_460px_at_40%_0%,color-mix(in_oklab,var(--page-tint,transparent)_30%,transparent),transparent)] bg-no-repeat outline-none [background-attachment:local]"
          >
            <ThemeBackdrop scroller />
            <div className={cn("relative mx-auto w-full px-4 pb-10 pt-2 md:px-8", wide ? "max-w-none" : "max-w-6xl")}>{children}</div>
          </main>
        </div>
        <RightPanel />
      </div>
      <PlayerBar className="hidden md:block" />
      <MiniPlayer className="md:hidden" />
      <MobileTabBar className="md:hidden" />
      <FullScreenPlayer />
      <VizPlayerBridge />
      <PlaylistDialogs />
      <MetadataDialogs />
      <EqualizerDialog />
      <StorageDialogs />
      <RadioContinuation />
      <AutoplayContinuation />
      <LyricsPrefsSync />
      <LyricsChangeHost />
      <QueueSync />
      <QueueFreshness />
      <ConnectBridge />
      <VisualizerLiveBridge />
      <DesktopIntegration />
    </div>
  );
}
