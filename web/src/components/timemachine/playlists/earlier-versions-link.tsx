"use client";

/**
 * Sonara Time Machine (Phase 41), W2: the playlist page's "Earlier versions" link to the playlist's versions on a time
 * slider (`/time-machine/playlists/[id]`). The playlist page shows it with its History (own playlists, `vault.use`);
 * it appears once that Time Machine page is built, to people who may use Time Machine.
 */
import { History } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canUseTimeMachine, timeMachinePageBuilt } from "@/lib/timemachine/nav";

export function EarlierVersionsLink({ playlistId }: { playlistId: string }) {
  const user = useCurrentUser();
  if (!timeMachinePageBuilt("playlists") || !canUseTimeMachine(user)) return null;
  return (
    <Button variant="outline" className="justify-self-start" asChild>
      <Link href={`/time-machine/playlists/${playlistId}`} data-testid="playlist-earlier-versions">
        <History aria-hidden /> Earlier versions
      </Link>
    </Button>
  );
}
