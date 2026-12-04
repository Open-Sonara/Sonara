"use client";

import { RotateCw } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { SonaraLogo } from "@/components/layout/logo";
import { MiniPlayer } from "@/components/player/mini-player";
import { PlayerBar } from "@/components/player/player-bar";
import { Button } from "@/components/ui/button";
import { loadOffline, offlineSupport, offlineUser } from "@/lib/offline/offline";
import { useOfflineStore } from "@/stores/offline-store";
import { OfflineShellContent } from "./offline";

/**
 * Opening Sonara with no connection: if music was saved on this device, show it (with the player)
 * instead of "server unavailable". Nothing here contacts the server.
 */
export function OfflineBoot({ fallback, onRetry }: { fallback: ReactNode; onRetry: () => void }) {
  const [state, setState] = useState<"checking" | "offline" | "none">("checking");
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const support = offlineSupport();
      if (!support.supported) return setState("none");
      const [user, data] = await Promise.all([offlineUser(), loadOffline().catch(() => null)]);
      if (cancelled) return;
      if (!user || !data || data.collections.length === 0) return setState("none");
      useOfflineStore.getState().set({
        enabled: true,
        supported: true,
        online: false,
        collections: data.collections,
        sizes: new Map([...data.tracks].map(([id, t]) => [id, t.size])),
      });
      setState("offline");
    })();
    return () => {
      cancelled = true;
    };
  }, []);
  if (state === "checking") return null;
  if (state === "none") return <>{fallback}</>;
  return (
    <div className="flex h-dvh flex-col overflow-hidden pt-safe" data-testid="offline-shell">
      <header className="flex h-14 items-center justify-between gap-3 border-b px-4">
        <SonaraLogo markClassName="size-5" />
        <Button variant="outline" size="sm" onClick={onRetry}>
          <RotateCw aria-hidden /> Try to reconnect
        </Button>
      </header>
      <main id="main" className="scrollbar-thin min-h-0 flex-1 overflow-y-auto p-4 md:p-8">
        <div className="mx-auto max-w-2xl">
          <h1 className="mb-4 text-2xl font-semibold tracking-tight">Offline music</h1>
          <OfflineShellContent />
        </div>
      </main>
      <PlayerBar className="hidden md:block" />
      <MiniPlayer className="md:hidden" />
    </div>
  );
}
