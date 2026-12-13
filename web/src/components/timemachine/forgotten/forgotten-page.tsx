"use client";

/**
 * Sonara Time Machine (Phase 41), W2: Forgotten favorites (`/time-machine/forgotten`). Recordings you played a lot and
 * not for a long time, by your thresholds, each with what it rests on: its best 12 months, when it was last played,
 * how much you played it recently, and what else makes it a favorite (a dated favorite, your rating, your playlists).
 * A favorite is a suggestion, never "you forgot": when your recent listening may not all be in Sonara the page says so.
 * Dismissing one (undo restores it) keeps it out of the list; leaving it out of Time Machine is an exclusion (undo
 * removes the exclusion). Play, shuffle, queue and save the list.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { EyeOff, Hourglass, RefreshCw, RotateCcw, X } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Label } from "@/components/ui/label";
import { EmptyState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { errorMessage } from "@/lib/api/errors";
import { retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import {
  boostTexts,
  FORGOTTEN_FILTERS,
  forgottenApi,
  forgottenEvidence,
  forgottenKeys,
  forgottenLine,
  itemTitle,
  stateText,
  uncertainText,
  type ForgottenFilter,
  type ForgottenItem,
  type ForgottenPage as Page,
} from "@/lib/timemachine/forgotten";
import { nextOffset, renumber } from "@/lib/timemachine/lists";
import type { TimeMachinePreferences } from "@/lib/timemachine/types";
import { ItemActions } from "../shared/item-actions";
import { ItemList } from "../shared/item-list";
import { PeriodPicker } from "../shared/period-picker";
import { LoadError, MoreButton, RowButton, SectionHeading, SettingsLink, StoredNote } from "../w2/common";

const PAGE = 50;

/** The thresholds in words: what makes a recording show up here. */
export function thresholdsText(t: TimeMachinePreferences["forgotten"]): string {
  return `Shown when you played a recording at least ${t.min_plays.toLocaleString("en-US")} times, not in the last ${t.min_days_since.toLocaleString("en-US")} days, and at most ${t.max_recent_plays.toLocaleString("en-US")} ${t.max_recent_plays === 1 ? "time" : "times"} in the last ${t.recent_days.toLocaleString("en-US")} days.`;
}

function Evidence({ item, recentDays }: { item: ForgottenItem; recentDays: number | null }) {
  const line = forgottenLine(item, recentDays);
  const boosts = boostTexts(forgottenEvidence(item));
  const uncertain = uncertainText(item);
  const state = item.forgotten ? stateText(item.forgotten) : null;
  return (
    <span className="grid gap-0.5" data-testid="timemachine-forgotten-evidence">
      {line && <span>{line}</span>}
      {boosts.length > 0 && <span>{boosts.join(" · ")}</span>}
      {uncertain && <span className="text-amber-700 dark:text-amber-400">Not certain: {uncertain}</span>}
      {state && <span>{state}</span>}
    </span>
  );
}

export function ForgottenFavorites() {
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState<Extract<ForgottenFilter, "active" | "rediscovered" | "dismissed">>("active");
  const [byPeriod, setByPeriod] = useState(false);
  const [period, setPeriod] = useState<string | null>(null);
  const [certainOnly, setCertainOnly] = useState(false);
  const [excluding, setExcluding] = useState<ForgottenItem | null>(null);
  const query = { state: filter, period: byPeriod ? period : null, uncertain: certainOnly ? false : null, limit: PAGE };
  const prefs = useQuery({ queryKey: timeMachineKeys.preferences, queryFn: timeMachineApi.preferences, retry: retryUnlessDisabled });
  const list = useInfiniteQuery({
    queryKey: forgottenKeys.list(query),
    queryFn: ({ pageParam }) => forgottenApi.list({ ...query, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last: Page) => nextOffset(last),
    retry: retryUnlessDisabled,
    enabled: !byPeriod || Boolean(period),
  });
  const pages = list.data?.pages;
  const items = useMemo(() => (pages ? renumber(pages.map((p) => p.items)) : []), [pages]) as ForgottenItem[];
  const first = pages?.[0];
  const recentDays = prefs.data?.forgotten.recent_days ?? null;

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: forgottenKeys.all });
    void queryClient.invalidateQueries({ queryKey: timeMachineKeys.overview });
  };
  const restore = useMutation({
    mutationFn: (key: string) => forgottenApi.restore(key),
    onSuccess: refresh,
    onError: (e) => toast.error(errorMessage(e, "Couldn’t bring it back.")),
  });
  const dismiss = useMutation({
    mutationFn: (item: ForgottenItem) => forgottenApi.dismiss(item.key),
    onSuccess: (_, item) => {
      refresh();
      toast.success(`Dismissed “${itemTitle(item)}”`, { action: { label: "Undo", onClick: () => restore.mutate(item.key) } });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t dismiss it.")),
  });
  const unexclude = useMutation({
    mutationFn: (id: string) => forgottenApi.removeExclusion(id),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: timeMachineKeys.all }),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t undo it.")),
  });
  const exclude = useMutation({
    mutationFn: (item: ForgottenItem) => forgottenApi.exclude(item.key),
    onSuccess: (result, item) => {
      setExcluding(null);
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.all });
      toast.success(`“${itemTitle(item)}” is left out of Time Machine`, { action: { label: "Undo", onClick: () => unexclude.mutate(result.exclusion_id) } });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t leave it out.")),
  });
  const recompute = useMutation({
    mutationFn: () => forgottenApi.recompute(),
    onSuccess: () => {
      refresh();
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.jobs });
      toast.success("Working out your forgotten favorites again");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start it.")),
  });

  const empty = FORGOTTEN_FILTERS.find((f) => f.value === filter)?.empty ?? "Nothing here.";
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-forgotten">
      <SectionHeading
        title="Forgotten favorites"
        description="Recordings you played a lot and haven’t played for a long time. They’re suggestions from the listening Sonara knows, not a judgement."
        actions={
          <Button variant="outline" onClick={() => recompute.mutate()} disabled={recompute.isPending || Boolean(first?.pending)} data-testid="timemachine-forgotten-recompute">
            <RefreshCw aria-hidden /> Work out again
          </Button>
        }
      />
      {prefs.data && (
        <p className="text-sm text-muted-foreground" data-testid="timemachine-forgotten-thresholds">
          {thresholdsText(prefs.data.forgotten)} <SettingsLink />
        </p>
      )}

      {/* The filter tabs control the list below them (their tab panel). */}
      <Tabs value={filter} onValueChange={(v) => setFilter(v as typeof filter)} className="grid min-w-0 gap-5">
        <div className="grid min-w-0 gap-3">
          <TabsList aria-label="Which favorites" className="h-auto flex-wrap">
            {FORGOTTEN_FILTERS.map((f) => (
              <TabsTrigger key={f.value} value={f.value} data-testid={`timemachine-forgotten-filter-${f.value}`}>
                {f.label}
              </TabsTrigger>
            ))}
          </TabsList>
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            <div className="flex items-center gap-2">
              <Checkbox id="tm-forgotten-period" checked={byPeriod} onCheckedChange={(v) => setByPeriod(v === true)} data-testid="timemachine-forgotten-by-period" />
              <Label htmlFor="tm-forgotten-period">Only favorites from a period</Label>
            </div>
            <div className="flex items-center gap-2">
              <Checkbox id="tm-forgotten-certain" checked={certainOnly} onCheckedChange={(v) => setCertainOnly(v === true)} data-testid="timemachine-forgotten-certain" />
              <Label htmlFor="tm-forgotten-certain">Leave out ones Sonara isn’t sure about</Label>
            </div>
          </div>
          {byPeriod && <PeriodPicker value={period} onChange={setPeriod} label="Their best months fall in" />}
        </div>

        <TabsContent value={filter} className="min-w-0">
          {list.isPending && (!byPeriod || period) ? (
            <LoadingRegion label="Loading forgotten favorites">
              <ListSkeleton rows={5} />
            </LoadingRegion>
          ) : list.isError ? (
            <LoadError error={list.error} title="Couldn’t load forgotten favorites" onRetry={() => void list.refetch()} />
          ) : first ? (
            <div className="grid min-w-0 gap-3">
              {first.uncertain && (
                <p className="rounded-xl border border-amber-500/40 bg-amber-500/5 p-3 text-sm" role="note" data-testid="timemachine-forgotten-uncertain">
                  {first.uncertain.message} So some of these may not be forgotten at all: Sonara can’t tell.
                </p>
              )}
              <StoredNote computedAt={first.computed_at} pending={first.pending} jobId={first.job_id} onSettled={refresh} />
              {items.length > 0 && <ItemActions items={items} label="Forgotten favorites" contextId="forgotten" playlistName="Forgotten favorites" />}
              <ItemList
                items={items}
                label="Forgotten favorites"
                contextId="forgotten"
                numbering="index"
                evidence={(item) => <Evidence item={item as ForgottenItem} recentDays={recentDays} />}
                hidden={first.hidden}
                trailing={(raw) => {
                  const item = raw as ForgottenItem;
                  const title = itemTitle(item);
                  return (
                    <>
                      {item.forgotten?.state === "dismissed" ? (
                        <RowButton label={`Bring back ${title}`} icon={RotateCcw} onClick={() => restore.mutate(item.key)} disabled={restore.isPending} testId="timemachine-forgotten-restore" />
                      ) : (
                        <RowButton label={`Dismiss ${title}`} icon={X} onClick={() => dismiss.mutate(item)} disabled={dismiss.isPending} testId="timemachine-forgotten-dismiss" />
                      )}
                      <RowButton label={`Leave ${title} out of Time Machine`} icon={EyeOff} onClick={() => setExcluding(item)} testId="timemachine-forgotten-exclude" />
                    </>
                  );
                }}
                empty={<EmptyState icon={Hourglass} title={empty} description={filter === "active" ? "As you listen, or after importing your listening history, recordings that fit your thresholds show up here." : undefined} />}
              />
              <MoreButton hasMore={Boolean(list.hasNextPage)} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} testId="timemachine-forgotten-more" />
            </div>
          ) : null}
        </TabsContent>
      </Tabs>

      <ConfirmDialog
        open={excluding !== null}
        onOpenChange={(open) => !open && setExcluding(null)}
        title="Leave it out of Time Machine?"
        description={excluding ? `“${itemTitle(excluding)}” won’t appear anywhere in Time Machine, and its plays won’t count there. Your listening history keeps them; you can undo this.` : ""}
        confirmLabel="Leave it out"
        onConfirm={() => excluding && exclude.mutate(excluding)}
      />
    </div>
  );
}
