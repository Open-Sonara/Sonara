"use client";

/**
 * Sonara Watch (Phase 37), WN: this artist's upcoming releases with their dates at their real precision, and the person's reminders for them. Owned by WN.
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ReleaseRow, RemindButton, useReminderMap } from "@/components/watch/notify/common";
import { notifyApi, notifyKeys } from "@/lib/watch/notify";
import type { ArtistWatchPart, ArtistWatchPartProps } from "./types";

function SchedulePart({ artistId, name }: ArtistWatchPartProps) {
  const params = { artist_id: artistId, days: 365, limit: 20 };
  const upcoming = useQuery({ queryKey: notifyKeys.upcoming(params), queryFn: () => notifyApi.upcoming(params), retry: false });
  const reminders = useReminderMap((upcoming.data?.items.length ?? 0) > 0);
  if (upcoming.isPending) return <ListSkeleton rows={2} />;
  if (upcoming.isError) return <ErrorState error={upcoming.error} title={`Couldn’t load ${name}’s upcoming releases`} onRetry={() => void upcoming.refetch()} />;
  const items = upcoming.data.items;
  if (items.length === 0)
    return (
      <p className="text-sm text-muted-foreground" data-testid="artist-schedule-empty">
        No upcoming releases from {name} are known in the next year.
      </p>
    );
  return (
    <div className="grid gap-2" data-testid="artist-schedule">
      <ul className="divide-y rounded-2xl border bg-card" aria-label={`Upcoming releases from ${name}`}>
        {items.map((r) => (
          <ReleaseRow key={r.release_group_id} release={r} actions={<RemindButton release={r} reminders={reminders.get(r.release_group_id) ?? []} />} />
        ))}
      </ul>
      <Link href="/watch/calendar" className="justify-self-start text-sm underline-offset-4 hover:underline focus-visible:underline">
        Open the release calendar
      </Link>
    </div>
  );
}

export const Schedule: ArtistWatchPart = { available: true, heading: "Upcoming", Component: SchedulePart };
