"use client";

/**
 * Sonara Watch (Phase 37), WX: the Activity feed (§53.33): your own history (follows, monitoring, reminders,
 * targets …) merged with catalog changes about what you follow or monitor, newest first. Filters by kind, artist and
 * date. Used by `/watch/activity` and, for one artist, by the artist page's Activity tab. Never another person's
 * history; what your content restrictions hide is left out by the server.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { History, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { ACTIVITY_KIND_GROUPS, ACTIVITY_SOURCE_LABELS, type ActivityEntry, type ActivityFilters, activityKinds, centerApi, centerKeys, changeDetailText, dayBound } from "@/lib/watch/center";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";

function EntryRow({ entry, showArtist }: { entry: ActivityEntry; showArtist: boolean }) {
  const detail = entry.source === "change" ? changeDetailText(entry) : null;
  return (
    <li className="grid gap-1 px-4 py-3" data-testid="watch-activity-entry" data-source={entry.source} data-kind={entry.kind}>
      <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <p className="min-w-0 font-medium">
          {entry.title}
          {entry.count > 1 && <span className="ml-1 text-sm text-muted-foreground tabular-nums">×{entry.count}</span>}
        </p>
        <time dateTime={entry.at} title={formatDateTime(entry.at)} className="shrink-0 text-xs text-muted-foreground tabular-nums">
          {formatRelativeTime(entry.at)}
        </time>
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
        <ToneBadge tone="neutral">{ACTIVITY_SOURCE_LABELS[entry.source]}</ToneBadge>
        {entry.subtitle &&
          (entry.release_group_id ? (
            <Link href={`/watch/releases/${entry.release_group_id}`} className="min-w-0 truncate underline underline-offset-4">
              {entry.subtitle}
            </Link>
          ) : entry.collection_id ? (
            <Link href={`/collections/${entry.collection_id}`} className="min-w-0 truncate underline underline-offset-4">
              {entry.subtitle}
            </Link>
          ) : (
            <span className="min-w-0 truncate">{entry.subtitle}</span>
          ))}
        {!entry.subtitle && entry.release_group_id && (
          <Link href={`/watch/releases/${entry.release_group_id}`} className="underline underline-offset-4">
            Release details
          </Link>
        )}
        {showArtist && entry.artist_id && (
          <Link href={`/artists/${entry.artist_id}`} className="underline underline-offset-4">
            Artist
          </Link>
        )}
      </div>
      {detail && <p className="text-sm text-muted-foreground">{detail}</p>}
    </li>
  );
}

const KIND_OPTIONS = [{ value: "all", label: "Everything" }, ...ACTIVITY_KIND_GROUPS.map((g) => ({ value: g.key, label: g.label }))];

/** The feed with its filters. `fixed` narrows it to one artist or release (the artist page's tab). */
export function ActivityFeed({ fixed, onClearFixed, embedded = false }: { fixed?: Pick<ActivityFilters, "artist_id" | "musicbrainz_artist_id" | "release_group_id">; onClearFixed?: () => void; embedded?: boolean }) {
  const [group, setGroup] = useState("all");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const badRange = Boolean(from && to && from > to);
  const filters: ActivityFilters = {
    ...fixed,
    kind: activityKinds(group),
    since: badRange ? null : dayBound(from, false),
    until: badRange ? null : dayBound(to, true),
  };
  const feed = useInfiniteQuery({
    queryKey: centerKeys.activity(filters),
    queryFn: ({ pageParam }) => centerApi.activity({ ...filters, limit: 50, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    enabled: !badRange,
  });
  const items = feed.data?.pages.flatMap((p) => p.items) ?? [];
  const filtered = group !== "all" || Boolean(from) || Boolean(to);
  const oneArtist = Boolean(fixed?.artist_id || fixed?.musicbrainz_artist_id);
  const narrowed = oneArtist || Boolean(fixed?.release_group_id);
  return (
    <div className="grid min-w-0 gap-3" data-testid="watch-activity">
      <div className="flex flex-wrap items-end gap-3">
        <FormField label="Show" className="w-full sm:w-56">
          {(control) => <SelectField {...control} value={group} onValueChange={setGroup} options={KIND_OPTIONS} />}
        </FormField>
        <FormField label="From" className="w-full sm:w-44">
          {(control) => <Input {...control} type="date" value={from} max={to || undefined} onChange={(e) => setFrom(e.target.value)} />}
        </FormField>
        <FormField label="To" className="w-full sm:w-44" error={badRange ? "Choose a day after the first one." : null}>
          {(control) => <Input {...control} type="date" value={to} min={from || undefined} onChange={(e) => setTo(e.target.value)} />}
        </FormField>
        {filtered && (
          <Button
            variant="ghost"
            onClick={() => {
              setGroup("all");
              setFrom("");
              setTo("");
            }}
          >
            Clear filters
          </Button>
        )}
      </div>
      {narrowed && onClearFixed && (
        <p className="flex flex-wrap items-center gap-2 text-sm" data-testid="watch-activity-narrowed">
          <ToneBadge tone="neutral">{oneArtist ? "One artist" : "One release"}</ToneBadge>
          <Button variant="ghost" size="sm" onClick={onClearFixed}>
            <X aria-hidden /> Show everything
          </Button>
        </p>
      )}
      {badRange ? null : feed.isPending ? (
        <ListSkeleton rows={4} />
      ) : feed.isError ? (
        <ErrorState error={feed.error} title="Couldn’t load the activity" onRetry={() => void feed.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={History}
          title={filtered ? "Nothing matches these filters" : oneArtist ? "No activity for this artist yet" : "No activity yet"}
          description={
            filtered
              ? "Try another kind or a wider date range."
              : "When you follow or monitor artists and releases, what you do and what changes in the catalog about them shows up here."
          }
          className={embedded ? "py-8" : undefined}
        />
      ) : (
        <div className="grid gap-3">
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Activity">
            {items.map((entry) => (
              <EntryRow key={`${entry.source}-${entry.id}`} entry={entry} showArtist={!oneArtist} />
            ))}
          </ul>
          {feed.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void feed.fetchNextPage()} disabled={feed.isFetchingNextPage}>
              {feed.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
