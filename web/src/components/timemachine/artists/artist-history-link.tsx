"use client";

/**
 * Sonara Time Machine (Phase 41), W2: the artist page's "Your history" link to the artist's journey
 * (`/time-machine/artists/[id]`). Shown only once that page is built, to people who may use Time Machine, when Sonara
 * knows plays of the artist: the journey answer says so (`plays`), and is kept for the journey page so opening it is
 * instant. Nothing is shown while it loads, when Time Machine is off, or on an error.
 */
import { useQuery } from "@tanstack/react-query";
import { History } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { journeyKeys, journeysApi } from "@/lib/timemachine/journeys";
import { canUseTimeMachine, timeMachinePageBuilt } from "@/lib/timemachine/nav";

export function ArtistHistoryLink({ artistId }: { artistId: string }) {
  const user = useCurrentUser();
  const enabled = timeMachinePageBuilt("artists") && canUseTimeMachine(user);
  const journey = useQuery({
    queryKey: journeyKeys.journey(artistId),
    queryFn: () => journeysApi.journey(artistId),
    enabled,
    retry: false,
    staleTime: 10 * 60_000,
    refetchOnWindowFocus: false,
  });
  if (!enabled || !journey.data || journey.data.plays <= 0) return null;
  return (
    <Button variant="outline" size="lg" className="h-11 gap-2 rounded-full px-4" asChild>
      <Link href={`/time-machine/artists/${artistId}`} data-testid="artist-your-history">
        <History className="size-4" aria-hidden /> Your history
      </Link>
    </Button>
  );
}
