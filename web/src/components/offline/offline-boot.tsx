"use client";

import { RotateCw } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { LastNumbers } from "@/components/insights/offline/last-numbers";
import { SonaraLogo } from "@/components/layout/logo";
import { MiniPlayer } from "@/components/player/mini-player";
import { PlayerBar } from "@/components/player/player-bar";
import { Button } from "@/components/ui/button";
import { type LastAnswers, lastAnswers } from "@/lib/insights/w1/last-numbers";
import { readAnswers } from "@/lib/insights/w1/offline";
import { loadOffline, offlineSupport, offlineUser } from "@/lib/offline/offline";
import { useOfflineStore } from "@/stores/offline-store";
import { OfflineShellContent } from "./offline";

/**
 * Opening Sonara with no connection: if music was saved on this device, show it (with the player), and the last numbers of
 * Insights, instead of "server unavailable". Nothing here contacts the server.
 */
export function OfflineBoot({ fallback, onRetry }: { fallback: ReactNode; onRetry: () => void }) {
  const [state, setState] = useState<"checking" | "offline" | "none">("checking");
  // Phase 43: the last numbers of Insights, for reading.
  const [numbers, setNumbers] = useState<LastAnswers | null>(null);
  const saved = useOfflineStore((s) => s.collections.length > 0);
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const support = offlineSupport();
      if (!support.supported) return setState("none");
      const [user, data, answers] = await Promise.all([offlineUser(), loadOffline().catch(() => null), readAnswers().catch(() => [])]);
      if (cancelled) return;
      const last = lastAnswers(answers.filter((a) => !user || a.owner === user.id));
      if ((!user || !data || data.collections.length === 0) && !last) return setState("none");
      setNumbers(last);
      useOfflineStore.getState().set({
        enabled: true,
        supported: true,
        online: false,
        collections: data?.collections ?? [],
        sizes: new Map([...(data?.tracks ?? [])].map(([id, t]) => [id, t.size])),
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
          <h1 className="mb-4 text-2xl font-semibold tracking-tight">{saved ? "Offline music" : "Offline"}</h1>
          <OfflineShellContent />
          {numbers && <LastNumbers answers={numbers} />}
        </div>
      </main>
      <PlayerBar className="hidden md:block" />
      <MiniPlayer className="md:hidden" />
    </div>
  );
}
