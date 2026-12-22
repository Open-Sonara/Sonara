"use client";

/**
 * Sonara Visualizer (Phase 44), U5: in the list of devices to play on, what follows your music from outside right now
 * (displays, overlays in a stream, programs with a key), with the way to see and end them. Nothing while nothing does, or
 * while the Visualizer is off for the person or they can't open that page. Asks the server only while the list is open.
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { displaysApi, displaysKeys } from "@/lib/viz-app/displays/api";
import type { Companion } from "@/lib/viz-app/displays/types";
import { DISPLAYS_PAGE } from "@/lib/viz-app/displays/words";
import { canOpenVizPage } from "@/lib/viz-app/nav";
import { useSessionFacts } from "@/lib/viz-app/on-for-me";

const NAMES: Record<Companion["role"], [string, string]> = {
  display: ["screen", "screens"],
  overlay: ["overlay in a stream", "overlays in a stream"],
  reader: ["program with a key", "programs with a key"],
};

/** "2 screens and an overlay in a stream", or null for none. */
export function followingWords(companions: readonly Pick<Companion, "role">[]): string | null {
  const parts = (Object.keys(NAMES) as Companion["role"][])
    .map((role) => {
      const n = companions.filter((c) => c.role === role).length;
      if (!n) return null;
      return n === 1 ? `${role === "overlay" ? "an" : "a"} ${NAMES[role][0]}` : `${n} ${NAMES[role][1]}`;
    })
    .filter((p): p is string => p !== null);
  if (!parts.length) return null;
  const text = parts.length === 1 ? parts[0] : `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
  return text[0].toUpperCase() + text.slice(1);
}

export function FollowingNow({ onDone }: { onDone?: () => void }) {
  const { user, visualizer } = useSessionFacts();
  const allowed = visualizer && canOpenVizPage(user, "displays");
  const sessions = useQuery({ queryKey: displaysKeys.sessions, queryFn: ({ signal }) => displaysApi.sessions(signal), enabled: allowed, staleTime: 15_000, retry: false });
  const words = allowed ? followingWords(sessions.data?.companions ?? []) : null;
  if (!words) return null;
  const many = (sessions.data?.companions.length ?? 0) > 1;
  return (
    <p className="px-2 text-xs text-muted-foreground" data-testid="following-now">
      {words} {many ? "follow" : "follows"} your music now.{" "}
      <Link href={DISPLAYS_PAGE} onClick={onDone} className="font-medium text-foreground underline-offset-4 hover:underline">
        See them
      </Link>
    </p>
  );
}
