"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarClock, Disc3 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { collectionKeys } from "@/lib/collections/api";
import { completionText, STATE_LABELS } from "@/lib/collections/labels";
import {
  ACQUISITION_LABELS,
  MODE_LABELS,
  type MonitoredRelease,
  monitoringApi,
  monitoringKeys,
  releaseDateText,
  releaseTypeSingular,
  type UpcomingRelease,
  usageText,
} from "@/lib/collections/monitoring";
import { formatRelativeTime } from "@/lib/utils/format";
import { RELEASE_STOP_PROMISE } from "./monitor-release";
import { SectionIntro } from "./monitored-artists";

function ReleaseRow({ release, onStop }: { release: MonitoredRelease; onStop: (r: MonitoredRelease) => void }) {
  const meta = [release.artist_name, release.release_date ? releaseDateText(release.release_date) : null, MODE_LABELS[release.mode] ?? release.mode, `Acquisition: ${ACQUISITION_LABELS[release.acquisition_mode] ?? release.acquisition_mode}`]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className="grid gap-2 px-4 py-3 sm:flex sm:flex-wrap sm:items-center sm:justify-between" data-testid="monitored-release">
      <div className="grid min-w-0 gap-0.5">
        <Link href={`/collections/${release.collection_id}`} className="truncate font-medium underline-offset-4 hover:underline focus-visible:underline">
          {release.name}
        </Link>
        <p className="text-xs text-muted-foreground">{meta}</p>
        <p className="text-xs text-muted-foreground">{release.refreshed_at ? `Checked ${formatRelativeTime(release.refreshed_at)}` : "Not checked yet"}</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {release.kind === "release" && <ToneBadge tone="neutral">Album only</ToneBadge>}
        {release.state !== "active" && <ToneBadge tone={release.state === "paused" ? "warning" : "neutral"}>{STATE_LABELS[release.state]}</ToneBadge>}
        <span className="text-sm tabular-nums text-muted-foreground" data-testid="monitored-release-completion">
          {completionText({ completion: release.completion, provisional: false })}
        </span>
        {release.album_id && (
          <Button variant="outline" size="sm" className="h-8" aria-label={`Stop monitoring ${release.name}`} onClick={() => onStop(release)}>
            Stop monitoring
          </Button>
        )}
      </div>
    </li>
  );
}

/** `/collections/releases`: releases you monitor one by one (a release group with your preferred edition). */
export function MonitoredReleases() {
  const queryClient = useQueryClient();
  const [stopping, setStopping] = useState<MonitoredRelease | null>(null);
  const prefs = useQuery({ queryKey: monitoringKeys.preferences, queryFn: monitoringApi.preferences, retry: false });
  const list = useInfiniteQuery({
    queryKey: monitoringKeys.releases,
    queryFn: ({ pageParam }) => monitoringApi.monitoredReleases({ limit: 50, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const stop = useMutation({
    mutationFn: (r: MonitoredRelease) => monitoringApi.unmonitorAlbum(r.album_id as string),
    onSuccess: (_, r) => {
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      toast.success(`Stopped monitoring ${r.name}. Your music stays.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t stop monitoring.")),
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const usage = prefs.data ? usageText(prefs.data.usage.monitored_releases, prefs.data.server.max_monitored_releases_per_user, "monitored releases") : null;
  return (
    <div className="grid min-w-0 gap-4" data-testid="monitored-releases-page">
      <SectionIntro
        title="Monitored releases"
        description="Albums you monitor one by one. Sonara watches them for new editions and lists the recordings of the edition you prefer that are missing."
        extra={usage && <p className="text-sm tabular-nums text-muted-foreground">{usage}</p>}
      />
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load your monitored releases" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Disc3} title="No monitored releases yet" description="Open an album’s page and choose Monitor release. It then shows up here with what’s missing." />
      ) : (
        <div className="grid gap-3">
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Monitored releases">
            {items.map((r) => (
              <ReleaseRow key={r.collection_id} release={r} onStop={setStopping} />
            ))}
          </ul>
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </div>
      )}
      <ConfirmDialog
        open={stopping !== null}
        onOpenChange={(open) => !open && setStopping(null)}
        title={`Stop monitoring ${stopping?.name ?? "this release"}?`}
        description={RELEASE_STOP_PROMISE}
        confirmLabel="Stop monitoring"
        onConfirm={() => (stopping ? stop.mutateAsync(stopping) : undefined)}
      />
    </div>
  );
}

function UpcomingRow({ release }: { release: UpcomingRelease }) {
  const kind = [releaseTypeSingular(release.release_type), ...release.secondary_types.map((t) => t.replace(/_/g, " "))].join(", ");
  const when = releaseDateText(release.release_date, release.date_precision);
  return (
    <li className="grid gap-2 px-4 py-3 sm:flex sm:flex-wrap sm:items-center sm:justify-between" data-testid="upcoming-release">
      <div className="grid min-w-0 gap-0.5">
        <p className="truncate font-medium">{release.title}</p>
        <p className="text-xs text-muted-foreground">
          {release.artist_id ? (
            <Link href={`/artists/${release.artist_id}`} className="underline underline-offset-4">
              {release.artist_name ?? "Artist"}
            </Link>
          ) : (
            (release.artist_name ?? "Unknown artist")
          )}
          {` · ${kind}`}
          {release.editions > 1 && ` · ${release.editions} editions`}
          {release.provider && ` · listed by ${release.provider}`}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <ToneBadge tone="neutral">Announced</ToneBadge>
        <ToneBadge tone="warning">Not available yet</ToneBadge>
        <span className="text-sm tabular-nums" data-testid="upcoming-date">
          {release.date_precision === "day" ? `Expected ${when}` : `Expected in ${when}`}
        </span>
      </div>
    </li>
  );
}

/** `/collections/upcoming`: announced releases of artists you monitor (placeholders, never available recordings). */
export function UpcomingReleases() {
  const list = useInfiniteQuery({
    queryKey: monitoringKeys.upcoming,
    queryFn: ({ pageParam }) => monitoringApi.upcoming({ limit: 50, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="grid min-w-0 gap-4" data-testid="upcoming-releases-page">
      <SectionIntro
        title="Upcoming releases"
        description="Releases of artists you monitor that a catalog lists with a future date. They’re announcements: nothing can be played or requested until they come out."
      />
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load upcoming releases" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={CalendarClock}
          title="No announced releases"
          description="When a catalog lists a release of an artist you monitor with a future date, it shows up here until it comes out."
        />
      ) : (
        <div className="grid gap-3">
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Upcoming releases">
            {items.map((r) => (
              <UpcomingRow key={r.release_group_id} release={r} />
            ))}
          </ul>
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
