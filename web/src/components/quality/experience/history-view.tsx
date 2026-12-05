"use client";

/**
 * Sonara Quality (Phase 36), QX: Upgrade History (`/quality/history`, §52.33): the upgrades and rollbacks running
 * now (the quality job list), then the quality history with filters kept in the URL and CSV or JSON exports of what
 * the filters show. People who don't manage Quality see their own actions and plain entries about recordings they
 * can see; the server decides (and the exports follow the same rules).
 */
import { useInfiniteQuery, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, History, Loader2, X } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useRef } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { tracksApi } from "@/lib/api/endpoints";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { qualityJobsApi, qualityKeys } from "@/lib/quality/api";
import {
  ACTION_GROUPS,
  experienceApi,
  experienceKeys,
  exportUrl,
  HISTORY_OUTCOMES,
  historyFilters,
  type HistoryView as View,
  historyViewFrom,
  JOB_KIND_LABELS,
  jobStatusText,
  OUTCOME_LABELS,
} from "@/lib/quality/experience";
import type { QualityJob, QualityJobListParams } from "@/lib/quality/types";
import { HistoryEntryItem } from "./history-entry";

const ALL = "__all";
const ACTIVE_KINDS: QualityJobListParams[] = [
  { kind: "upgrade", active: true, limit: 50 },
  { kind: "rollback", active: true, limit: 50 },
];

function ActiveUpgrades() {
  const queryClient = useQueryClient();
  const results = useQueries({ queries: ACTIVE_KINDS.map((params) => ({ queryKey: qualityKeys.jobList(params), queryFn: () => qualityJobsApi.list(params) })) });
  const pending = results.some((r) => r.isPending);
  const failed = results.find((r) => r.isError);
  const jobs: QualityJob[] = results.flatMap((r) => r.data?.items ?? []).sort((a, b) => b.created_at.localeCompare(a.created_at));
  // When an upgrade or a rollback finishes, its history entries exist: refresh the list below.
  const ids = jobs.map((j) => j.id).join(",");
  const previous = useRef(ids);
  useEffect(() => {
    if (previous.current !== ids) void queryClient.invalidateQueries({ queryKey: ["quality", "history"] });
    previous.current = ids;
  }, [ids, queryClient]);
  return (
    <section aria-labelledby="quality-active-title" className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4" data-testid="quality-active-upgrades">
      <h2 id="quality-active-title" className="flex items-center gap-2 text-base font-semibold">
        <Loader2 className="size-4 text-muted-foreground" aria-hidden /> Active upgrades and rollbacks
      </h2>
      {pending ? (
        <ListSkeleton rows={2} />
      ) : failed ? (
        <ErrorState error={failed.error} title="Couldn’t load active upgrades" onRetry={() => results.forEach((r) => void r.refetch())} />
      ) : jobs.length === 0 ? (
        <p className="text-sm text-muted-foreground">No upgrade or rollback is running or waiting.</p>
      ) : (
        <ul className="grid gap-1.5">
          {jobs.map((j) => (
            <li key={j.id} className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm" data-testid="quality-active-job">
              <span className="min-w-0">
                {JOB_KIND_LABELS[j.kind]}
                {j.track_id && (
                  <>
                    {" · "}
                    <Link href={`/tracks/${j.track_id}`} className="underline underline-offset-4">
                      the recording
                    </Link>
                  </>
                )}
              </span>
              <span className="flex items-center gap-2 text-xs text-muted-foreground">
                {j.waiting_for === "approval" && <ToneBadge tone="warning">Needs approval</ToneBadge>}
                {jobStatusText(j)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function TrackChip({ trackId, onClear }: { trackId: string; onClear: () => void }) {
  const track = useQuery({ queryKey: ["tracks", "detail", trackId], queryFn: () => tracksApi.get(trackId), staleTime: 60_000 });
  const name = track.data ? track.data.title : track.isPending ? "Loading…" : "A recording";
  return (
    <p className="flex flex-wrap items-center gap-2 text-sm" data-testid="quality-history-track">
      <span>
        Only{" "}
        <Link href={`/tracks/${trackId}`} className="font-medium underline underline-offset-4">
          {name}
        </Link>
      </span>
      <Button variant="ghost" size="sm" className="min-h-6" onClick={onClear}>
        <X aria-hidden /> Show every recording
      </Button>
    </p>
  );
}

function Filters({ view, set }: { view: View; set: (patch: Partial<Record<keyof View, string | boolean | undefined>>) => void }) {
  return (
    <div className="grid grid-cols-1 gap-3 min-[480px]:grid-cols-2 lg:grid-cols-4" data-testid="quality-history-filters">
      <div className="grid min-w-0 gap-1.5">
        <Label htmlFor="history-group" className="text-xs text-muted-foreground">
          Show
        </Label>
        <SelectField id="history-group" value={view.group ?? ALL} onValueChange={(v) => set({ group: v === ALL ? undefined : v })} options={[{ value: ALL, label: "Everything" }, ...ACTION_GROUPS.map((g) => ({ value: g.key, label: g.label }))]} />
      </div>
      <div className="grid min-w-0 gap-1.5">
        <Label htmlFor="history-outcome" className="text-xs text-muted-foreground">
          Outcome
        </Label>
        <SelectField id="history-outcome" value={view.outcome ?? ALL} onValueChange={(v) => set({ outcome: v === ALL ? undefined : v })} options={[{ value: ALL, label: "Any outcome" }, ...HISTORY_OUTCOMES.map((o) => ({ value: o, label: OUTCOME_LABELS[o] }))]} />
      </div>
      <div className="grid min-w-0 gap-1.5">
        <Label htmlFor="history-from" className="text-xs text-muted-foreground">
          From
        </Label>
        <Input id="history-from" type="date" value={view.from ?? ""} max={view.to} onChange={(e) => set({ from: e.target.value || undefined })} />
      </div>
      <div className="grid min-w-0 gap-1.5">
        <Label htmlFor="history-to" className="text-xs text-muted-foreground">
          To
        </Label>
        <Input id="history-to" type="date" value={view.to ?? ""} min={view.from} onChange={(e) => set({ to: e.target.value || undefined })} />
      </div>
      <div className="flex min-h-6 items-center gap-2">
        <Checkbox id="history-verified" checked={Boolean(view.verified)} onCheckedChange={(v) => set({ verified: v === true || undefined })} />
        <Label htmlFor="history-verified" className="text-sm font-normal">
          Only verified
        </Label>
      </div>
      <div className="flex min-h-6 items-center gap-2">
        <Checkbox id="history-mine" checked={Boolean(view.mine)} onCheckedChange={(v) => set({ mine: v === true || undefined })} />
        <Label htmlFor="history-mine" className="text-sm font-normal">
          Only what I did
        </Label>
      </div>
    </div>
  );
}

/** `/quality/history`. */
export function HistoryView() {
  const user = useCurrentUser();
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const view = useMemo(() => historyViewFrom(params), [params]);
  const filters = useMemo(() => historyFilters(view, user?.id), [view, user?.id]);
  const list = useInfiniteQuery({
    queryKey: experienceKeys.history(filters),
    queryFn: ({ pageParam }) => experienceApi.history(filters, pageParam, 50),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const set = (patch: Partial<Record<keyof View, string | boolean | undefined>>) => {
    const next = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries(patch)) {
      if (value === undefined || value === false || value === "") next.delete(key);
      else next.set(key, String(value));
    }
    const query = next.toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  };
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const filtered = Object.keys(view).length > 0;
  return (
    <div className="grid min-w-0 gap-4" data-testid="quality-history">
      <ActiveUpgrades />
      <section aria-labelledby="quality-history-title" className="grid min-w-0 gap-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="grid min-w-0 gap-1">
            <h2 id="quality-history-title" className="text-base font-semibold">
              History
            </h2>
            <p className="max-w-prose text-sm text-muted-foreground">Analyses, upgrades, replacements, backups, rollbacks and profile changes, with the quality before and after. Entries keep a recording’s name after it’s deleted, and never say where files are stored.</p>
          </div>
          <div className="flex flex-wrap gap-2" data-testid="quality-history-export">
            <Button variant="outline" asChild>
              <a href={exportUrl("csv", filters)} download>
                <Download aria-hidden /> Export CSV
              </a>
            </Button>
            <Button variant="outline" asChild>
              <a href={exportUrl("json", filters)} download>
                <Download aria-hidden /> Export JSON
              </a>
            </Button>
          </div>
        </div>
        <Filters view={view} set={set} />
        {view.track && <TrackChip trackId={view.track} onClear={() => set({ track: undefined })} />}
        {list.isPending ? (
          <ListSkeleton rows={5} />
        ) : list.isError ? (
          <ErrorState error={list.error} title="Couldn’t load the history" onRetry={() => void list.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState icon={History} title={filtered ? "Nothing matches these filters" : "No quality history yet"} description={filtered ? "Try another time range or show everything." : "Analyses, upgrades, backups and rollbacks are recorded here as they happen."} />
        ) : (
          <>
            <ul className="divide-y rounded-2xl border bg-card" data-testid="quality-history-list">
              {items.map((entry) => (
                <HistoryEntryItem key={entry.id} entry={entry} />
              ))}
            </ul>
            {list.hasNextPage && (
              <Button variant="outline" className="justify-self-center" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
                {list.isFetchingNextPage ? "Loading…" : "Show more"}
              </Button>
            )}
          </>
        )}
        <p className="text-xs text-muted-foreground">Exports hold what these filters show, as you may see it: no file locations or links. CSV cells that would start a spreadsheet formula are escaped.</p>
      </section>
    </div>
  );
}
