"use client";

/**
 * Sonara Time Machine (Phase 41), W3: Listening eras (`/time-machine/eras`). The analysis (start it, follow it live,
 * run it again; what it read, window by window), the eras on a strip and as a list with what each rests on, and the
 * person's changes: keep, rename or re-date, split, merge, hide, delete, or name an era of their own.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, EyeOff, Eye, Merge, MoreHorizontal, Pencil, Plus, ScanSearch, Scissors, Trash2 } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { Switch } from "@/components/ui/switch";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { analysisProgressText, ERA_STATUS_LABELS, ERA_WINDOW_LABELS, eraKeys, erasApi, eraSpan, localToday, sortEras, titleBasisText, windowReasonText, type Era, type EraList, type EraStatus } from "@/lib/timemachine/eras";
import { countLabel, formatDay, formatInstantDay } from "@/lib/timemachine/format";
import type { ResolvedPeriod } from "@/lib/timemachine/types";
import { cn } from "@/lib/utils";
import { TimeMachineOff } from "../time-machine-shell";
import { EraFormDialog, MergeErasDialog, SplitEraDialog, useEraActions, useEraRefresh } from "./era-dialogs";
import { EraStrip } from "./era-strip";

const ACTIVE = new Set(["queued", "running", "waiting"]);

function AnalysisWindows() {
  const analysis = useQuery({ queryKey: eraKeys.analysis, queryFn: erasApi.analysis, retry: false });
  if (analysis.isPending) return <ListSkeleton rows={2} />;
  if (analysis.isError) return <p className="text-sm text-muted-foreground">{errorMessage(analysis.error, "Couldn’t load the analysis.")}</p>;
  const windows = analysis.data.windows;
  return (
    <div className="max-h-96 overflow-auto rounded-lg border" role="region" aria-label="What the analysis read, window by window" tabIndex={0}>
      <table className="w-full min-w-[32rem] text-left text-sm">
        <caption className="sr-only">What the analysis read, window by window</caption>
        <thead className="sticky top-0 bg-muted text-xs text-muted-foreground">
          <tr>
            <th scope="col" className="px-3 py-2 font-medium">
              Window
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              Plays
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              Counted
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              Top genre
            </th>
          </tr>
        </thead>
        <tbody>
          {windows.map((w) => (
            <tr key={w.start} className="border-t">
              <td className="px-3 py-1.5 whitespace-nowrap">
                {formatDay(w.start)} – {formatDay(w.end)}
                {w.departure && <span className="text-muted-foreground"> · a change starts here</span>}
              </td>
              <td className="px-3 py-1.5 tabular-nums">{w.plays.toLocaleString("en-US")}</td>
              <td className="px-3 py-1.5">{w.qualifies ? "Yes" : windowReasonText(w.reason)}</td>
              <td className="px-3 py-1.5">{w.top.genres?.label ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function AnalysisPanel({ list }: { list: EraList }) {
  const queryClient = useQueryClient();
  const refresh = useEraRefresh();
  const [jobId, setJobId] = useState<string | null>(list.job?.id ?? null);
  const running = list.job && ACTIVE.has(list.job.status) ? list.job : null;
  const watched = jobId ?? running?.id ?? null;
  const job = useQuery({
    queryKey: timeMachineKeys.job(watched ?? "none"),
    queryFn: () => timeMachineApi.job(watched as string),
    enabled: watched !== null,
    initialData: running && running.id === watched ? running : undefined,
    refetchInterval: (q) => (q.state.data && !ACTIVE.has(q.state.data.status) ? false : 4000),
  });
  const current = job.data && ACTIVE.has(job.data.status) ? job.data : null;
  const handled = useRef<string | null>(null);
  const finished = job.data && !ACTIVE.has(job.data.status) ? job.data : null;
  useEffect(() => {
    if (!finished || handled.current === finished.id) return;
    handled.current = finished.id;
    refresh();
    if (finished.status === "failed") toast.error(finished.error || "The analysis failed.");
  }, [finished, refresh]);
  const analyze = useMutation({
    mutationFn: erasApi.analyze,
    onSuccess: ({ job: started }) => {
      setJobId(started.id);
      queryClient.setQueryData(timeMachineKeys.job(started.id), started);
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.jobs });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the analysis.")),
  });
  const a = list.analysis;
  const windowWord = ERA_WINDOW_LABELS[list.window];
  const busy = Boolean(current) || analyze.isPending;
  return (
    <section aria-labelledby="timemachine-era-analysis" className="grid gap-3 rounded-2xl border bg-card p-4" data-testid="timemachine-era-analysis">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="timemachine-era-analysis" className="text-base font-semibold tracking-tight">
          Analysis
        </h3>
        <Button onClick={() => analyze.mutate()} disabled={busy} variant={a ? "outline" : "default"} data-testid="timemachine-era-analyze">
          <ScanSearch aria-hidden /> {busy ? "Analyzing…" : a ? "Analyze again" : "Find my eras"}
        </Button>
      </div>
      {current ? (
        <div className="grid gap-2" role="status" aria-live="polite" data-testid="timemachine-era-progress">
          <p className="text-sm">{analysisProgressText(current, list.window)}</p>
          {typeof current.progress?.total === "number" && current.progress.total > 0 && (
            <Progress className="h-2" value={Math.min(100, (Number(current.progress.windows ?? 0) / Number(current.progress.total)) * 100)} aria-label="Analysis progress" />
          )}
        </div>
      ) : a ? (
        <div className="grid gap-1.5 text-sm">
          <p>
            Last analyzed on {formatInstantDay(a.created_at, "long")}: {countLabel(a.windows_total ?? 0, "window")} of your history in {windowWord},{" "}
            {(a.qualifying ?? 0).toLocaleString("en-US")} with enough listening, {countLabel(a.eras ?? 0, "era")} found
            {a.new ? ` (${a.new.toLocaleString("en-US")} new)` : ""}.
          </p>
          {a.stale && <p className="text-muted-foreground">Your listening history changed since then. Analyze again to include it.</p>}
          <details className="grid gap-2">
            <summary className="inline-flex min-h-6 cursor-pointer items-center rounded text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">What the analysis read</summary>
            <div className="mt-2">
              <AnalysisWindows />
            </div>
          </details>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">
          Sonara reads your history in {windowWord}. A {windowWord.replace(/s$/, "")} counts when Sonara covers all of it and it has at least 30 plays; a clear change in what you played starts a new era. Names come only from what you played most.
        </p>
      )}
    </section>
  );
}

function EraRow({ era, today, selected, onSelect, covers = false }: { era: Era; today: string; selected: boolean; onSelect: (on: boolean) => void; covers?: boolean }) {
  const { update, remove } = useEraActions();
  const [editing, setEditing] = useState(false);
  const [splitting, setSplitting] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const checkId = useId();
  const basis = titleBasisText(era);
  const summary = (era.signals?.summary ?? []).slice(0, 2);
  const plays = era.signals?.plays;
  return (
    <li id={`era-${era.id}`} className={cn("flex min-w-0 scroll-mt-24 items-start gap-3 rounded-2xl border bg-card p-4", covers && "border-foreground ring-1 ring-foreground")} data-testid="timemachine-era-row" data-covers={covers || undefined}>
      <div className="pt-1">
        <Checkbox id={checkId} checked={selected} onCheckedChange={(v) => onSelect(v === true)} aria-label={`Select ${era.title} to merge`} />
      </div>
      <div className="grid min-w-0 flex-1 gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <Link href={`/time-machine/eras/${era.id}`} className="min-w-0 rounded font-semibold break-words underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            {era.title}
          </Link>
          <ToneBadge tone={era.status === "accepted" ? "good" : "neutral"}>{ERA_STATUS_LABELS[era.status]}</ToneBadge>
          {era.origin === "user" && <ToneBadge tone="neutral">Named by you</ToneBadge>}
          {covers && <ToneBadge tone="neutral">In the period you came from</ToneBadge>}
        </div>
        <p className="text-sm text-muted-foreground">
          {eraSpan(era)}
          {typeof plays === "number" ? ` · ${countLabel(plays, "play")}` : ""}
        </p>
        {basis && <p className="text-sm">{basis}.</p>}
        {summary.length > 0 && (
          <ul className="grid gap-0.5 text-sm text-muted-foreground">
            {summary.map((line, i) => (
              <li key={i}>{line.text}</li>
            ))}
          </ul>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        {era.status === "proposed" && (
          <Button variant="outline" size="sm" onClick={() => update.mutate({ id: era.id, changes: { status: "accepted" } })} disabled={update.isPending} aria-label={`Keep ${era.title}`} data-testid="timemachine-era-keep">
            <Check aria-hidden /> Keep
          </Button>
        )}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon" aria-label={`More for ${era.title}`}>
              <MoreHorizontal aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={() => setEditing(true)}>
              <Pencil aria-hidden /> Edit
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => setSplitting(true)} disabled={era.start_day === era.end_day}>
              <Scissors aria-hidden /> Split
            </DropdownMenuItem>
            {era.status === "hidden" ? (
              <DropdownMenuItem onSelect={() => update.mutate({ id: era.id, changes: { status: "accepted" } })}>
                <Eye aria-hidden /> Show again
              </DropdownMenuItem>
            ) : (
              <DropdownMenuItem onSelect={() => update.mutate({ id: era.id, changes: { status: "hidden" } })}>
                <EyeOff aria-hidden /> Hide
              </DropdownMenuItem>
            )}
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" onSelect={() => setDeleting(true)}>
              <Trash2 aria-hidden /> Delete
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {editing && <EraFormDialog open={editing} onOpenChange={setEditing} era={era} today={today} />}
      {splitting && <SplitEraDialog era={era} open={splitting} onOpenChange={setSplitting} />}
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete “${era.title}”?`}
        description={era.origin === "detected" ? "A later analysis may propose it again. To keep it away, hide it instead." : "The era you named is deleted. Memories that refer to it keep its name."}
        confirmLabel="Delete"
        destructive
        onConfirm={() => remove.mutateAsync(era)}
      />
    </li>
  );
}

/**
 * The period a link asked for (`?period=`, from the Timeline): its name and days from the server, and the eras that
 * overlap it, which the list marks and scrolls to.
 */
function usePeriodFromLink(): { spec: string | null; period: ResolvedPeriod | null; failed: boolean } {
  const spec = useSearchParams().get("period");
  const resolved = useQuery({ queryKey: timeMachineKeys.resolve(spec ?? ""), queryFn: () => timeMachineApi.resolve(spec as string), enabled: Boolean(spec), retry: retryUnlessDisabled, staleTime: 60_000 });
  return { spec, period: resolved.data?.items[0] ?? null, failed: resolved.isError };
}

export function ErasPage() {
  const [showHidden, setShowHidden] = useState(false);
  const fromLink = usePeriodFromLink();
  const statuses: EraStatus[] = showHidden ? ["proposed", "accepted", "hidden"] : ["proposed", "accepted"];
  const list = useQuery({ queryKey: eraKeys.list(statuses), queryFn: () => erasApi.list(statuses), retry: retryUnlessDisabled });
  const asked = fromLink.period;
  const covering = new Set(asked && list.data ? list.data.items.filter((e) => e.start_day <= asked.end_day && e.end_day >= asked.start_day).map((e) => e.id) : []);
  const firstCovering = list.data ? (sortEras(list.data.items).find((e) => covering.has(e.id))?.id ?? null) : null;
  const scrolled = useRef(false);
  useEffect(() => {
    // once: the first era of the linked period comes into view
    if (!firstCovering || scrolled.current) return;
    scrolled.current = true;
    document.getElementById(`era-${firstCovering}`)?.scrollIntoView({ block: "center" });
  }, [firstCovering]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [merging, setMerging] = useState(false);
  const [creating, setCreating] = useState(false);
  const hiddenId = useId();
  const today = localToday();
  const heading = (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Listening eras</h2>
        <p className="max-w-prose text-sm text-muted-foreground">Stretches of your listening with a character of their own, found in your history. Keep the ones that fit, change them, or name your own.</p>
      </div>
      <Button variant="outline" onClick={() => setCreating(true)} data-testid="timemachine-era-create">
        <Plus aria-hidden /> Name an era
      </Button>
    </div>
  );
  if (list.isPending) {
    return (
      <div className="grid gap-5">
        {heading}
        <ListSkeleton rows={4} />
      </div>
    );
  }
  if (list.isError) {
    const reason = disabledReason(list.error);
    if (reason) return <TimeMachineOff reason={reason} />;
    return (
      <div className="grid gap-5">
        {heading}
        <ErrorState error={list.error} title="Couldn’t load your listening eras" onRetry={() => void list.refetch()} />
      </div>
    );
  }
  const data = list.data;
  const eras = sortEras(data.items);
  const visible = eras.filter((e) => e.status !== "hidden");
  const chosen = eras.filter((e) => selected.has(e.id));
  const first = [data.analysis?.first_day, ...visible.map((e) => e.start_day)].filter((d): d is string => Boolean(d)).sort()[0];
  const last = [data.analysis?.last_day, ...visible.map((e) => e.end_day)].filter((d): d is string => Boolean(d)).sort().at(-1);
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-eras">
      {heading}
      <AnalysisPanel key={data.job?.id ?? "idle"} list={data} />
      {fromLink.spec && (asked || fromLink.failed) && (
        <p role="status" className="rounded-xl border bg-muted/30 px-3 py-2 text-sm" data-testid="timemachine-eras-period">
          {fromLink.failed || !asked
            ? "The period in the link couldn’t be read, so every era is shown."
            : covering.size > 0
              ? `${countLabel(covering.size, "era")} ${covering.size === 1 ? "overlaps" : "overlap"} ${asked.label} (${formatDay(asked.start_day)} to ${formatDay(asked.end_day)}): marked below.`
              : `No era overlaps ${asked.label} (${formatDay(asked.start_day)} to ${formatDay(asked.end_day)}).`}
        </p>
      )}
      {visible.length > 0 && first && last && <EraStrip eras={visible} first={first} last={last} />}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">
          {countLabel(data.counts.accepted, "kept era")} · {countLabel(data.counts.proposed, "proposed era")}
          {data.counts.hidden > 0 ? ` · ${data.counts.hidden.toLocaleString("en-US")} hidden` : ""}
        </p>
        <div className="flex flex-wrap items-center gap-3">
          {chosen.length >= 2 && (
            <Button variant="outline" size="sm" onClick={() => setMerging(true)} data-testid="timemachine-era-merge">
              <Merge aria-hidden /> Merge {chosen.length} eras
            </Button>
          )}
          {data.counts.hidden > 0 && (
            <div className="flex items-center gap-2">
              <Switch id={hiddenId} checked={showHidden} onCheckedChange={setShowHidden} />
              <Label htmlFor={hiddenId} className="text-sm font-normal">
                Show hidden eras
              </Label>
            </div>
          )}
        </div>
      </div>
      {eras.length === 0 ? (
        <EmptyState
          icon={ScanSearch}
          title={data.analysis ? "No eras found" : "No eras yet"}
          description={
            data.analysis
              ? "The analysis didn’t find stretches of at least two windows with enough listening and a clear character. You can still name eras of your own."
              : "Find your eras with the analysis above, or name an era of your own."
          }
        />
      ) : (
        <ul className="grid gap-2" aria-label="Your listening eras">
          {eras.map((era) => (
            <EraRow
              key={era.id}
              era={era}
              today={today}
              covers={covering.has(era.id)}
              selected={selected.has(era.id)}
              onSelect={(on) =>
                setSelected((s) => {
                  const next = new Set(s);
                  if (on) next.add(era.id);
                  else next.delete(era.id);
                  return next;
                })
              }
            />
          ))}
        </ul>
      )}
      {merging && <MergeErasDialog eras={chosen} open={merging} onOpenChange={setMerging} onMerged={() => setSelected(new Set())} />}
      {creating && <EraFormDialog open={creating} onOpenChange={setCreating} today={today} />}
    </div>
  );
}
