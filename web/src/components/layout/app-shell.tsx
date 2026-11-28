"use client";

import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";
import { FullScreenPlayer } from "@/components/player/full-screen-player";
import { MiniPlayer } from "@/components/player/mini-player";
import { PlayerBar } from "@/components/player/player-bar";
import { QueueSync } from "@/components/player/queue-sync";
import { ConnectBridge } from "@/components/connect/connect-bridge";
import { usePlayerShortcuts } from "@/components/player/use-player-shortcuts";
import { AutoplayContinuation, RadioContinuation } from "@/components/discovery/radio";
import { MetadataDialogs } from "@/components/metadata/metadata-dialogs";
import { PlaylistDialogs } from "@/components/playlists/playlist-dialogs";
import { SonaraLogo } from "./logo";
import { MobileTabBar } from "./mobile-tab-bar";
import { RightPanel } from "./right-panel";
import { Sidebar } from "./sidebar";
import { UserMenu } from "./user-menu";
import { MaintenanceBanner, MaintenanceGate } from "./maintenance";
import { OfflineBanner, OfflineManager } from "@/components/offline/offline";
import { NowPlayingAnnouncer } from "@/components/player/now-playing-info";
import { NotificationBell } from "@/components/notifications/notification-center";
import { RealtimeBridge } from "./realtime-bridge";
import { VideoStage } from "@/components/videos/video-stage";

/** Transparent over the page header; gains a backdrop once the page scrolls. */
function useScrolled(): boolean {
  const [scrolled, setScrolled] = useState(false);
  useEffect(() => {
    const main = document.getElementById("main");
    if (!main) return;
    const onScroll = () => setScrolled(main.scrollTop > 8);
    onScroll();
    main.addEventListener("scroll", onScroll, { passive: true });
    return () => main.removeEventListener("scroll", onScroll);
  }, []);
  return scrolled;
}

function TopBar() {
  const scrolled = useScrolled();
  return (
    <header
      className={cn(
        "sticky top-0 z-20 flex h-14 items-center justify-between gap-3 border-b px-4 transition-[background-color,border-color] duration-200 md:h-16 md:px-8",
        scrolled ? "border-border/60 bg-background/80 backdrop-blur-md supports-[backdrop-filter]:bg-background/70" : "border-transparent",
      )}
    >
      <Link
        href="/"
        aria-label="Sonara home"
        className="rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring md:hidden"
      >
        <SonaraLogo markClassName="size-5" />
      </Link>
      <div className="ml-auto flex items-center gap-1">
        <NotificationBell />
        <UserMenu />
      </div>
    </header>
  );
}

/**
 * Signed-in layout. Desktop: sidebar · main · optional right panel, with the
 * player bar along the bottom. Phones (< 768px): mini-player above a bottom
 * tab bar.
 */
export function AppShell({ children }: { children: ReactNode }) {
  return (
    <MaintenanceGate>
      <Shell>{children}</Shell>
    </MaintenanceGate>
  );
}

function Shell({ children }: { children: ReactNode }) {
  usePlayerShortcuts();
  return (
    <div className="flex h-dvh flex-col overflow-hidden">
      <MaintenanceBanner />
      <OfflineBanner />
      <OfflineManager />
      <RealtimeBridge />
      <VideoStage />
      <NowPlayingAnnouncer />
      <a
        href="#main"
        className="sr-only z-50 rounded-md bg-brand px-3 py-2 text-sm font-medium text-brand-foreground focus:not-sr-only focus:fixed focus:left-3 focus:top-3"
      >
        Skip to content
      </a>
      <div className="flex min-h-0 flex-1">
        <Sidebar className="hidden md:flex" />
        <main
          id="main"
          tabIndex={-1}
          className="scrollbar-thin min-w-0 flex-1 overflow-y-auto overflow-x-hidden bg-[radial-gradient(ellipse_110%_460px_at_40%_0%,color-mix(in_oklab,var(--page-tint,transparent)_30%,transparent),transparent)] bg-no-repeat outline-none [background-attachment:local]"
        >
          <TopBar />
          <div className="mx-auto w-full max-w-6xl px-4 pb-10 pt-2 md:px-8">{children}</div>
        </main>
        <RightPanel />
      </div>
      <PlayerBar className="hidden md:block" />
      <MiniPlayer className="md:hidden" />
      <MobileTabBar className="md:hidden" />
      <FullScreenPlayer />
      <PlaylistDialogs />
      <MetadataDialogs />
      <RadioContinuation />
      <AutoplayContinuation />
      <QueueSync />
      <ConnectBridge />
    </div>
  );
}
