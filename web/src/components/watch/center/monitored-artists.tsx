"use client";

/**
 * Sonara Watch (Phase 37), WX: Monitored artists (`/watch/artists`, moved from `/collections/artists`). Every artist
 * you follow or monitor, in the library or not: the effective policy with where each value comes from, the latest
 * and the next release, the last successful catalog check, and pause, resume, refresh, stop and profile changes, one
 * by one or for a selection. Library artists use Collections' artist routes; artists outside the library use Watch's
 * follow routes. Stopping never removes music.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { History, Pause, Play, Radar, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useDeferredValue, useState } from "react";
import { toast } from "sonner";
import { STOP_PROMISE } from "@/components/collections/monitor-artist";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { collectionKeys } from "@/lib/collections/api";
import { completionText } from "@/lib/collections/labels";
import { MODE_LABELS, monitoringApi, profilesApi, monitoringKeys } from "@/lib/collections/monitoring";
import { type ArtistFilter, centerApi, centerKeys, type MonitoredArtistView } from "@/lib/watch/center";
import { watchKeys } from "@/lib/watch/api";
import { engineApi } from "@/lib/watch/engine";
import { formatRelativeTime } from "@/lib/utils/format";
import { CatalogNotice, CenterIntro, FilterButtons, PolicyList, releaseWhen } from "./shared";

const FILTERS = [
  { value: "all", label: "All" },
  { value: "followed", label: "Followed" },
  { value: "monitored", label: "Monitored" },
  { value: "paused", label: "Paused" },
] as const satisfies readonly { value: ArtistFilter; label: string }[];

/** One action on one row, through the route that fits the artist (library artists: Collections; others: Watch). */
export const artistActions: {
  pause: (a: MonitoredArtistView) => Promise<unknown>;
  resume: (a: MonitoredArtistView) => Promise<unknown>;
  refresh: (a: MonitoredArtistView) => Promise<unknown>;
  stop: (a: MonitoredArtistView) => Promise<unknown>;
  profile: (a: MonitoredArtistView, profileId: UUID | null) => Promise<unknown>;
} = {
  pause: (a: MonitoredArtistView) => engineApi.pause(a.follow_id),
  resume: (a: MonitoredArtistView) => engineApi.resume(a.follow_id),
  refresh: (a: MonitoredArtistView) => (a.artist_id ? monitoringApi.refreshArtist(a.artist_id) : engineApi.refresh(a.follow_id)),
  stop: (a: MonitoredArtistView) => (a.artist_id ? monitoringApi.unmonitorArtist(a.artist_id) : engineApi.update(a.follow_id, { monitoring: { mode: "disabled" } })),
  profile: (a: MonitoredArtistView, profileId: UUID | null) =>
    a.artist_id ? monitoringApi.updateArtist(a.artist_id, { profile_id: profileId }) : engineApi.update(a.follow_id, { monitoring: { profile_id: profileId } }),
};

type BulkAction = "pause" | "resume" | "refresh" | "stop" | "profile";

/** Which rows an action applies to (the others are skipped, never failed). */
export function appliesTo(action: BulkAction, a: MonitoredArtistView): boolean {
  if (a.state === "off") return false;
  if (action === "pause") return a.state === "active";
  if (action === "resume") return a.state === "paused";
  return true;
}

function checkText(a: MonitoredArtistView, localOnly: boolean): string {
  if (a.state === "off") return "Not monitored: new releases appear in Watch, the catalog isn’t checked for this artist";
  const parts = [a.last_success_at ? `Last successful check ${formatRelativeTime(a.last_success_at)}` : localOnly ? "Not checked: this server checks no catalog" : "Not checked yet"];
  if (a.state === "paused") parts.push("paused, nothing is checked");
  else if (a.monitoring === "manual") parts.push("checked only when you ask");
  else if (a.next_check_at) parts.push(`next check ${formatRelativeTime(a.next_check_at)}`);
  return parts.join(" · ");
}

function ReleaseLink({ label, release }: { label: string; release: MonitoredArtistView["latest_release"] }) {
  if (!release) return null;
  return (
    <span className="min-w-0">
      {label}:{" "}
      <Link href={`/watch/releases/${release.release_group_id}`} className="underline underline-offset-4">
        {release.title}
      </Link>{" "}
      <span className="text-muted-foreground">({releaseWhen(release)})</span>
    </span>
  );
}

function ArtistRow({
  artist,
  selected,
  onSelect,
  canMonitor,
  localOnly,
  onStop,
}: {
  artist: MonitoredArtistView;
  selected: boolean;
  onSelect: (checked: boolean) => void;
  canMonitor: boolean;
  localOnly: boolean;
  onStop: (a: MonitoredArtistView) => void;
}) {
  const queryClient = useQueryClient();
  const act = useMutation({
    mutationFn: (action: "pause" | "resume" | "refresh") => artistActions[action](artist),
    onSuccess: (_, action) => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.artists });
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.all });
      const words = { pause: `Paused monitoring ${artist.name}. Nothing is checked until you resume.`, resume: `Resumed monitoring ${artist.name}.`, refresh: `Checking ${artist.name}’s releases within the catalog request budget.` };
      toast.success(words[action]);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change monitoring.")),
  });
  const monitored = artist.state !== "off";
  const activity = artist.artist_id ? `/watch/activity?artist_id=${artist.artist_id}` : artist.musicbrainz_artist_id ? `/watch/activity?musicbrainz_artist_id=${artist.musicbrainz_artist_id}` : null;
  const meta = [
    monitored ? (MODE_LABELS[artist.monitoring] ?? artist.monitoring) : null,
    artist.profile ? `Profile ${artist.profile.name}` : null,
  ].filter(Boolean);
  return (
    <li className="grid gap-2 px-4 py-3" data-testid="monitored-artist" data-state={artist.state}>
      <div className="flex min-w-0 flex-wrap items-start gap-3">
        {canMonitor && <Checkbox aria-label={`Select ${artist.name}`} checked={selected} onCheckedChange={(c) => onSelect(c === true)} className="mt-1" />}
        <div className="grid min-w-0 flex-1 gap-1">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            {artist.artist_id ? (
              <Link href={`/artists/${artist.artist_id}`} className="truncate font-medium underline-offset-4 hover:underline focus-visible:underline">
                {artist.name}
              </Link>
            ) : (
              <span className="truncate font-medium">{artist.name}</span>
            )}
            {!artist.in_library && <ToneBadge tone="neutral">Not in your library</ToneBadge>}
            {artist.followed && <ToneBadge tone="neutral">Followed</ToneBadge>}
            {artist.state === "active" && <ToneBadge tone="good">Monitored</ToneBadge>}
            {artist.state === "paused" && <ToneBadge tone="warning">{artist.paused_reason === "cap" ? "Paused: over your limit" : "Paused"}</ToneBadge>}
            {artist.last_error && <ToneBadge tone="bad">Last check failed</ToneBadge>}
          </div>
          {meta.length > 0 && <p className="text-xs text-muted-foreground">{meta.join(" · ")}</p>}
          <div className="flex min-w-0 flex-wrap gap-x-4 gap-y-0.5 text-xs">
            <ReleaseLink label="Latest" release={artist.latest_release} />
            <ReleaseLink label="Next" release={artist.upcoming_release} />
          </div>
          <p className="text-xs text-muted-foreground">{checkText(artist, localOnly)}</p>
          {artist.last_error && <p className="text-xs text-muted-foreground">The last check said: {artist.last_error}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {artist.collection_id && (
            <Link href={`/collections/${artist.collection_id}`} className="text-sm tabular-nums underline underline-offset-4" data-testid="monitored-artist-completion">
              {completionText({ completion: artist.completion, provisional: false })}
            </Link>
          )}
          {activity && (
            <Button asChild variant="ghost" size="sm" className="h-8">
              <Link href={activity} aria-label={`Activity of ${artist.name}`}>
                <History aria-hidden /> Activity
              </Link>
            </Button>
          )}
          {canMonitor && artist.state === "active" && (
            <Button variant="outline" size="sm" className="h-8" aria-label={`Pause monitoring ${artist.name}`} onClick={() => act.mutate("pause")} disabled={act.isPending}>
              <Pause aria-hidden /> Pause
            </Button>
          )}
          {canMonitor && artist.state === "paused" && (
            <Button variant="outline" size="sm" className="h-8" aria-label={`Resume monitoring ${artist.name}`} onClick={() => act.mutate("resume")} disabled={act.isPending}>
              <Play aria-hidden /> Resume
            </Button>
          )}
          {canMonitor && artist.state === "active" && !localOnly && artist.catalog_state !== "none" && (
            <Button variant="outline" size="sm" className="h-8" aria-label={`Refresh ${artist.name}`} onClick={() => act.mutate("refresh")} disabled={act.isPending}>
              <RefreshCw aria-hidden /> Refresh
            </Button>
          )}
          {canMonitor && monitored && (
            <Button variant="outline" size="sm" className="h-8" aria-label={`Stop monitoring ${artist.name}`} onClick={() => onStop(artist)}>
              Stop monitoring
            </Button>
          )}
        </div>
      </div>
      {monitored && Object.keys(artist.policy).length > 0 && (
        <Collapsible className="sm:pl-7">
          <CollapsibleTrigger asChild>
            <Button variant="link" size="sm" className="h-auto px-0 text-xs">
              Effective policy
            </Button>
          </CollapsibleTrigger>
          <CollapsibleContent className="pt-2">
            <PolicyList policy={artist.policy} profileName={artist.profile?.name} testId="monitored-artist-policy" />
          </CollapsibleContent>
        </Collapsible>
      )}
    </li>
  );
}

function BulkBar({ selected, onDone }: { selected: MonitoredArtistView[]; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [profile, setProfile] = useState("keep");
  const [confirmStop, setConfirmStop] = useState(false);
  const profiles = useQuery({ queryKey: monitoringKeys.profiles, queryFn: profilesApi.list, retry: false });
  const run = useMutation({
    mutationFn: async ({ action, profileId }: { action: BulkAction; profileId?: UUID | null }) => {
      const rows = selected.filter((a) => appliesTo(action, a));
      const results = await Promise.allSettled(rows.map((a) => (action === "profile" ? artistActions.profile(a, profileId ?? null) : artistActions[action](a))));
      const failed = results.flatMap((r, i) => (r.status === "rejected" ? [{ name: rows[i].name, error: r.reason as unknown }] : []));
      return { done: rows.length - failed.length, failed, skipped: selected.length - rows.length };
    },
    onSuccess: ({ done, failed, skipped }) => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.artists });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      const tail = skipped > 0 ? ` ${skipped} didn’t apply.` : "";
      if (failed.length === 0) toast.success(`Done for ${done} artist${done === 1 ? "" : "s"}.${tail}`);
      else toast.error(`Done for ${done}; ${failed.length} failed (${failed[0].name}: ${errorMessage(failed[0].error)}).${tail}`);
      onDone();
    },
  });
  const options = [{ value: "keep", label: "Change profile…" }, { value: "none", label: "No profile" }, ...(profiles.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))];
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-xl border bg-muted/40 px-3 py-2" role="region" aria-label="Selected artists" data-testid="monitored-artists-bulk">
      <span className="text-sm font-medium tabular-nums">{selected.length} selected</span>
      <Button size="sm" variant="outline" onClick={() => run.mutate({ action: "pause" })} disabled={run.isPending}>
        Pause
      </Button>
      <Button size="sm" variant="outline" onClick={() => run.mutate({ action: "resume" })} disabled={run.isPending}>
        Resume
      </Button>
      <Button size="sm" variant="outline" onClick={() => setConfirmStop(true)} disabled={run.isPending}>
        Stop monitoring
      </Button>
      <div className="flex items-center gap-2">
        <label htmlFor="watch-bulk-profile" className="sr-only">
          Change profile
        </label>
        <SelectField
          id="watch-bulk-profile"
          aria-invalid={undefined}
          aria-describedby={undefined}
          className="w-48"
          value={profile}
          onValueChange={(v) => {
            setProfile("keep");
            if (v !== "keep") run.mutate({ action: "profile", profileId: v === "none" ? null : v });
          }}
          options={options}
          disabled={run.isPending}
        />
      </div>
      <Button size="sm" variant="ghost" onClick={onDone}>
        Clear selection
      </Button>
      <ConfirmDialog
        open={confirmStop}
        onOpenChange={setConfirmStop}
        title={`Stop monitoring ${selected.length} artist${selected.length === 1 ? "" : "s"}?`}
        description={STOP_PROMISE}
        confirmLabel="Stop monitoring"
        onConfirm={() => run.mutateAsync({ action: "stop" })}
      />
    </div>
  );
}

/** `/watch/artists`. */
export function MonitoredArtists() {
  const user = useCurrentUser();
  const canMonitor = hasPermission(user, "collections.use");
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState<ArtistFilter>("all");
  const [search, setSearch] = useState("");
  const q = useDeferredValue(search.trim());
  const [selected, setSelected] = useState<Set<UUID>>(() => new Set());
  const [stopping, setStopping] = useState<MonitoredArtistView | null>(null);
  const params = { filter, q: q || undefined };
  const list = useInfiniteQuery({
    queryKey: centerKeys.artists(params),
    queryFn: ({ pageParam }) => centerApi.artists({ ...params, limit: 50, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const stop = useMutation({
    mutationFn: (a: MonitoredArtistView) => artistActions.stop(a),
    onSuccess: (_, a) => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.artists });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      toast.success(`Stopped monitoring ${a.name}. Your music stays.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t stop monitoring.")),
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const catalog = list.data?.pages[0]?.catalog;
  const chosen = items.filter((a) => selected.has(a.follow_id));
  return (
    <div className="grid min-w-0 gap-4" data-testid="watch-monitored-artists">
      <CenterIntro
        title="Monitored artists"
        description="Artists you follow or monitor. Following shows their new releases in Watch; monitoring also checks the catalog for them and lists what’s missing. Nothing is downloaded unless your settings ask for it, and stopping never removes music."
      />
      <CatalogNotice catalog={catalog} />
      <div className="flex flex-wrap items-center justify-between gap-3">
        <FilterButtons label="Show" value={filter} onChange={setFilter} options={FILTERS} />
        <Input type="search" aria-label="Search artists" placeholder="Search artists" value={search} onChange={(e) => setSearch(e.target.value)} className="w-full sm:w-64" maxLength={200} />
      </div>
      {canMonitor && chosen.length > 0 && <BulkBar selected={chosen} onDone={() => setSelected(new Set())} />}
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load your artists" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Radar}
          title={q || filter !== "all" ? "No artists match" : "No followed or monitored artists yet"}
          description={q || filter !== "all" ? "Try another filter or search." : "Open an artist’s page to follow or monitor them. Sonara then shows their new releases here."}
        />
      ) : (
        <div className="grid gap-3">
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Monitored artists">
            {items.map((a) => (
              <ArtistRow
                key={a.follow_id}
                artist={a}
                canMonitor={canMonitor}
                localOnly={Boolean(catalog?.local_only)}
                selected={selected.has(a.follow_id)}
                onSelect={(checked) =>
                  setSelected((prev) => {
                    const next = new Set(prev);
                    if (checked) next.add(a.follow_id);
                    else next.delete(a.follow_id);
                    return next;
                  })
                }
                onStop={setStopping}
              />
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
        title={`Stop monitoring ${stopping?.name ?? "this artist"}?`}
        description={STOP_PROMISE}
        confirmLabel="Stop monitoring"
        onConfirm={() => (stopping ? stop.mutateAsync(stopping) : undefined)}
      />
    </div>
  );
}
