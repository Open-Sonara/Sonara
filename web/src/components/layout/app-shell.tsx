"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { FullScreenPlayer } from "@/components/player/full-screen-player";
import { MiniPlayer } from "@/components/player/mini-player";
import { PlayerBar } from "@/components/player/player-bar";
import { usePlayerShortcuts } from "@/components/player/use-player-shortcuts";
import { SonaraLogo } from "./logo";
import { MobileTabBar } from "./mobile-tab-bar";
import { RightPanel } from "./right-panel";
import { Sidebar } from "./sidebar";
import { UserMenu } from "./user-menu";

function TopBar() {
  return (
    <header className="sticky top-0 z-20 flex h-14 items-center justify-between gap-3 border-b border-transparent bg-background/80 px-4 backdrop-blur-md supports-[backdrop-filter]:bg-background/70 md:h-16 md:px-8">
      <Link
        href="/"
        aria-label="Sonara home"
        className="rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring md:hidden"
      >
        <SonaraLogo markClassName="size-5" />
      </Link>
      <div className="ml-auto">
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
  usePlayerShortcuts();
  return (
    <div className="flex h-dvh flex-col overflow-hidden">
      <a
        href="#main"
        className="sr-only z-50 rounded-md bg-brand px-3 py-2 text-sm font-medium text-brand-foreground focus:not-sr-only focus:fixed focus:left-3 focus:top-3"
      >
        Skip to content
      </a>
      <div className="flex min-h-0 flex-1">
        <Sidebar className="hidden md:flex" />
        <main id="main" tabIndex={-1} className="scrollbar-thin min-w-0 flex-1 overflow-y-auto overflow-x-hidden outline-none">
          <TopBar />
          <div className="mx-auto w-full max-w-6xl px-4 pb-10 pt-2 md:px-8">{children}</div>
        </main>
        <RightPanel />
      </div>
      <PlayerBar className="hidden md:grid" />
      <MiniPlayer className="md:hidden" />
      <MobileTabBar className="md:hidden" />
      <FullScreenPlayer />
    </div>
  );
}
