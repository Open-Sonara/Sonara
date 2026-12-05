"use client";

/**
 * Sonara Watch (Phase 37), WX: Monitored releases (`/watch/releases`, moved from `/collections/releases`). Releases you
 * monitor one by one, owned or not: lifecycle and date at its precision, completeness, the effective policy, the last
 * successful catalog check, and pause, resume, refresh and stop, one by one or for a selection. Pausing and resuming
 * use the release's collection; stopping an owned album uses Collections' album route, other releases Watch's.
 * Stopping never removes music.
 */
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Disc3, Pause, Play, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useDeferredValue, useState } from "react";
import { toast } from "sonner";
import { RELEASE_STOP_PROMISE } from "@/components/collections/monitor-release";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { completionText } from "@/lib/collections/labels";
import { MODE_LABELS, monitoringApi } from "@/lib/collections/monitoring";
import { watchKeys } from "@/lib/watch/api";
import { centerApi, centerKeys, type MonitoredReleaseView, type ReleaseFilter } from "@/lib/watch/center";
import { engineApi } from "@/lib/watch/engine";
import { formatRelativeTime } from "@/lib/utils/format";
import { CatalogNotice, CenterIntro, FilterButtons, LifecycleBadge, PolicyList, releaseWhen } from "./shared";

const FILTERS = [
  { value: "all", label: "All" },
  { value: "active", label: "Active" },
  { value: "paused", label: "Paused" },
] as const satisfies readonly { value: ReleaseFilter; label: string }[];

type Action = "pause" | "resume" | "refresh" | "stop";

export const releaseActions: Record<Action, (r: MonitoredReleaseView) => Promise<unknown>> = {
  pause: (r) => collectionsApi.pause(r.collection_id),
  resume: (r) => collectionsApi.resume(r.collection_id),
  refresh: (r) => (r.release_group_id ? engineApi.refreshRelease(r.release_group_id) : Promise.reject(new Error("This release has no catalog id yet, so it can’t be checked."))),
  // an owned album: Collections' album route (as before the move); a release outside the library: Watch's; a
  // release collection without either: archive it (Collections)
  stop: (r) => (r.album_id ? monitoringApi.unmonitorAlbum(r.album_id) : r.release_group_id ? engineApi.unmonitorRelease(r.release_group_id) : collectionsApi.archive(r.collection_id)),
};

export function releaseAppliesTo(action: Action, r: MonitoredReleaseView): boolean {
  if (action === "pause") return r.state === "active";
  if (action === "resume") return r.state === "paused";
  if (action === "refresh") return r.state === "active" && r.release_group_id !== null;
  return true;
}

function ReleaseRow({ release, selected, onSelect, localOnly, onStop }: { release: MonitoredReleaseView; selected: boolean; onSelect: (c: boolean) => void; localOnly: boolean; onStop: (r: MonitoredReleaseView) => void }) {
  const queryClient = useQueryClient();
  const act = useMutation({
    mutationFn: (action: "pause" | "resume" | "refresh") => releaseActions[action](release),
    onSuccess: (_, action) => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.releases });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      const words = { pause: `Paused ${release.name}. Nothing is checked until you resume.`, resume: `Resumed ${release.name}.`, refresh: `Checking ${release.name} within the catalog request budget.` };
      toast.success(words[action]);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change monitoring.")),
  });
  const detail = release.release_group_id ? `/watch/releases/${release.release_group_id}` : `/collections/${release.collection_id}`;
  const check = release.last_success_at ? `Last successful check ${formatRelativeTime(release.last_success_at)}` : localOnly ? "Not checked: this server checks no catalog" : "Not checked yet";
  const next = release.state === "paused" ? "paused, nothing is checked" : release.next_check_at ? `next check ${formatRelativeTime(release.next_check_at)}` : null;
  return (
    <li className="grid gap-2 px-4 py-3" data-testid="monitored-release" data-state={release.state}>
      <div className="flex min-w-0 flex-wrap items-start gap-3">
        <Checkbox aria-label={`Select ${release.name}`} checked={selected} onCheckedChange={(c) => onSelect(c === true)} className="mt-1" />
        <div className="grid min-w-0 flex-1 gap-1">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <Link href={detail} className="truncate font-medium underline-offset-4 hover:underline focus-visible:underline">
              {release.name}
            </Link>
            {release.release && <LifecycleBadge lifecycle={release.release.lifecycle} />}
            {release.state === "paused" && <ToneBadge tone="warning">Paused</ToneBadge>}
            {!release.album_id && <ToneBadge tone="neutral">Not in your library</ToneBadge>}
          </div>
          <p className="text-xs text-muted-foreground">
            {[
              release.artist_name,
              release.release ? releaseWhen(release.release) : null,
              MODE_LABELS[release.monitoring] ?? release.monitoring,
              release.profile ? `Profile ${release.profile.name}` : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
          <p className="text-xs text-muted-foreground">{[check, next].filter(Boolean).join(" · ")}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link href={`/collections/${release.collection_id}`} className="text-sm tabular-nums underline underline-offset-4" data-testid="monitored-release-completion">
            {completionText({ completion: release.completion, provisional: false })}
          </Link>
          {release.state === "active" && (
            <Button variant="outline" size="sm" className="h-8" aria-label={`Pause ${release.name}`} onClick={() => act.mutate("pause")} disabled={act.isPending}>
              <Pause aria-hidden /> Pause
            </Button>
          )}
          {release.state === "paused" && (
            <Button variant="outline" size="sm" className="h-8" aria-label={`Resume ${release.name}`} onClick={() => act.mutate("resume")} disabled={act.isPending}>
              <Play aria-hidden /> Resume
            </Button>
          )}
          {releaseAppliesTo("refresh", release) && !localOnly && (
            <Button variant="outline" size="sm" className="h-8" aria-label={`Refresh ${release.name}`} onClick={() => act.mutate("refresh")} disabled={act.isPending}>
              <RefreshCw aria-hidden /> Refresh
            </Button>
          )}
          <Button variant="outline" size="sm" className="h-8" aria-label={`Stop monitoring ${release.name}`} onClick={() => onStop(release)}>
            Stop monitoring
          </Button>
        </div>
      </div>
      {Object.keys(release.policy).length > 0 && (
        <Collapsible className="sm:pl-7">
          <CollapsibleTrigger asChild>
            <Button variant="link" size="sm" className="h-auto px-0 text-xs">
              Effective policy
            </Button>
          </CollapsibleTrigger>
          <CollapsibleContent className="pt-2">
            <PolicyList policy={release.policy} profileName={release.profile?.name} testId="monitored-release-policy" />
          </CollapsibleContent>
        </Collapsible>
      )}
    </li>
  );
}

/** `/watch/releases`. */
export function MonitoredReleases() {
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState<ReleaseFilter>("all");
  const [search, setSearch] = useState("");
  const q = useDeferredValue(search.trim());
  const [selected, setSelected] = useState<Set<UUID>>(() => new Set());
  const [stopping, setStopping] = useState<MonitoredReleaseView[] | null>(null);
  const params = { filter, q: q || undefined };
  const list = useInfiniteQuery({
    queryKey: centerKeys.releases(params),
    queryFn: ({ pageParam }) => centerApi.releases({ ...params, limit: 50, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const run = useMutation({
    mutationFn: async ({ action, rows }: { action: Action; rows: MonitoredReleaseView[] }) => {
      const apply = rows.filter((r) => releaseAppliesTo(action, r));
      const results = await Promise.allSettled(apply.map((r) => releaseActions[action](r)));
      const failed = results.flatMap((r, i) => (r.status === "rejected" ? [{ name: apply[i].name, error: r.reason as unknown }] : []));
      return { action, done: apply.length - failed.length, failed, skipped: rows.length - apply.length };
    },
    onSuccess: ({ action, done, failed, skipped }) => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.releases });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      const tail = skipped > 0 ? ` ${skipped} didn’t apply.` : "";
      const what = action === "stop" ? "Stopped monitoring" : "Done for";
      if (failed.length === 0) toast.success(`${what} ${done} release${done === 1 ? "" : "s"}.${action === "stop" ? " Your music stays." : ""}${tail}`);
      else toast.error(`${what} ${done}; ${failed.length} failed (${failed[0].name}: ${errorMessage(failed[0].error)}).${tail}`);
      setSelected(new Set());
    },
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const catalog = list.data?.pages[0]?.catalog;
  const chosen = items.filter((r) => selected.has(r.collection_id));
  return (
    <div className="grid min-w-0 gap-4" data-testid="watch-monitored-releases">
      <CenterIntro
        title="Monitored releases"
        description="Releases you monitor one by one, in your library or not. Sonara checks them for new editions and dates and lists the recordings of your preferred edition that are missing. Stopping never removes music."
      />
      <CatalogNotice catalog={catalog} />
      <div className="flex flex-wrap items-center justify-between gap-3">
        <FilterButtons label="Show" value={filter} onChange={setFilter} options={FILTERS} />
        <Input type="search" aria-label="Search releases" placeholder="Search releases" value={search} onChange={(e) => setSearch(e.target.value)} className="w-full sm:w-64" maxLength={200} />
      </div>
      {chosen.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border bg-muted/40 px-3 py-2" role="region" aria-label="Selected releases" data-testid="monitored-releases-bulk">
          <span className="text-sm font-medium tabular-nums">{chosen.length} selected</span>
          <Button size="sm" variant="outline" onClick={() => run.mutate({ action: "pause", rows: chosen })} disabled={run.isPending}>
            Pause
          </Button>
          <Button size="sm" variant="outline" onClick={() => run.mutate({ action: "resume", rows: chosen })} disabled={run.isPending}>
            Resume
          </Button>
          <Button size="sm" variant="outline" onClick={() => setStopping(chosen)} disabled={run.isPending}>
            Stop monitoring
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>
            Clear selection
          </Button>
        </div>
      )}
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load your monitored releases" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Disc3}
          title={q || filter !== "all" ? "No releases match" : "No monitored releases yet"}
          description={q || filter !== "all" ? "Try another filter or search." : "Open an album’s page, or a release from an artist’s discography, and monitor it. It then shows up here with what’s missing."}
        />
      ) : (
        <div className="grid gap-3">
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Monitored releases">
            {items.map((r) => (
              <ReleaseRow
                key={r.collection_id}
                release={r}
                localOnly={Boolean(catalog?.local_only)}
                selected={selected.has(r.collection_id)}
                onSelect={(checked) =>
                  setSelected((prev) => {
                    const next = new Set(prev);
                    if (checked) next.add(r.collection_id);
                    else next.delete(r.collection_id);
                    return next;
                  })
                }
                onStop={(row) => setStopping([row])}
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
        title={stopping && stopping.length === 1 ? `Stop monitoring ${stopping[0].name}?` : `Stop monitoring ${stopping?.length ?? 0} releases?`}
        description={RELEASE_STOP_PROMISE}
        confirmLabel="Stop monitoring"
        onConfirm={() => (stopping ? run.mutateAsync({ action: "stop", rows: stopping }) : undefined)}
      />
    </div>
  );
}
