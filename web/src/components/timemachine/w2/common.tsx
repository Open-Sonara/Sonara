"use client";

/**
 * Sonara Time Machine (Phase 41), W2: what W2's pages share: the section heading, the error that knows Time Machine
 * may be off, the note on a stored list (when it was computed, and a newer computation on its way: its job is watched
 * so the list refreshes when it's done), "Show more", and small facts.
 */
import { useQuery } from "@tanstack/react-query";
import type { LucideIcon } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/states";
import { disabledReason, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { jobProgressText } from "@/lib/timemachine/format";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import type { TimeMachineJob } from "@/lib/timemachine/types";
import { formatRelativeTime } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { TimeMachineOff } from "../time-machine-shell";

const SETTLED = new Set(["completed", "failed", "cancelled"]);

/** A W2 page's heading (an h2 under the center's "Time Machine"), its description and actions. */
export function SectionHeading({ title, description, actions, testId }: { title: string; description?: ReactNode; actions?: ReactNode; testId?: string }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-3" data-testid={testId}>
      <div className="grid min-w-0 gap-1">
        <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
        {description && <div className="max-w-prose text-sm text-muted-foreground">{description}</div>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

/** An error, or the "Time Machine is off" state when that's why (`409 timemachine_disabled`). */
export function LoadError({ error, title, onRetry }: { error: unknown; title: string; onRetry?: () => void }) {
  const reason = disabledReason(error);
  if (reason) return <TimeMachineOff reason={reason} />;
  return <ErrorState error={error} title={title} onRetry={onRetry} />;
}

/**
 * Watches a Time Machine job until it settles and then calls `onSettled` once (with the job). The realtime channel
 * refreshes the job's own query; polling every few seconds covers a missed event.
 */
export function useJobSettled(jobId: string | null | undefined, onSettled: (job: TimeMachineJob) => void) {
  const job = useQuery({
    queryKey: timeMachineKeys.job(jobId ?? "none"),
    queryFn: () => timeMachineApi.job(jobId as string),
    enabled: Boolean(jobId),
    refetchInterval: (query) => (query.state.data && SETTLED.has(query.state.data.status) ? false : 4000),
  });
  const fired = useRef<string | null>(null);
  const callback = useRef(onSettled);
  useEffect(() => {
    callback.current = onSettled;
  });
  const data = job.data;
  useEffect(() => {
    if (!data || !jobId || data.id !== jobId || !SETTLED.has(data.status) || fired.current === jobId) return;
    fired.current = jobId;
    callback.current(data);
  }, [data, jobId]);
  return job;
}

/** When a stored list was computed, and whether a newer computation is on its way (refreshing the list when done). */
export function StoredNote({ computedAt, pending, jobId, onSettled, what = "list" }: { computedAt: string | null; pending: boolean; jobId: string | null; onSettled: () => void; what?: string }) {
  const job = useJobSettled(pending ? jobId : null, () => onSettled());
  const running = pending && job.data && !SETTLED.has(job.data.status);
  if (!computedAt && !pending) return null;
  return (
    <p className="text-xs text-muted-foreground" role="status" data-testid="timemachine-stored-note">
      {computedAt ? `This ${what} was worked out ${formatRelativeTime(computedAt)}.` : `This ${what} hasn’t been worked out yet.`}
      {pending && <> {running && job.data ? `Updating it now (${jobProgressText({ kind: job.data.kind, status: job.data.status, waiting_for: job.data.waiting_for, progress: job.data.progress as Record<string, number> })}).` : "An update is on its way."}</>}
    </p>
  );
}

/** "Show more" for paged lists. */
export function MoreButton({ hasMore, loading, onLoad, label = "Show more", testId }: { hasMore: boolean; loading: boolean; onLoad: () => void; label?: string; testId?: string }) {
  if (!hasMore) return null;
  return (
    <Button variant="outline" className="justify-self-start" onClick={onLoad} disabled={loading} data-testid={testId}>
      {loading ? "Loading…" : label}
    </Button>
  );
}

/** A labelled number or value ("Plays 1,234"). */
export function Fact({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return (
    <div className={cn("grid min-w-0 gap-0.5 rounded-xl border bg-card px-3 py-2", className)}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="min-w-0 truncate text-sm font-semibold tabular-nums">{children}</dd>
    </div>
  );
}

/** A link to Time Machine's settings once that page is built; otherwise nothing. */
export function SettingsLink({ children = "Change in Time Machine settings" }: { children?: ReactNode }) {
  if (!timeMachinePageBuilt("settings")) return null;
  return (
    <Link href="/time-machine/settings" className="font-medium text-foreground underline underline-offset-4">
      {children}
    </Link>
  );
}

/** Notes the API sends with an answer (plain sentences), each on its own line. */
export function Notes({ notes, className }: { notes: readonly string[] | null | undefined; className?: string }) {
  if (!notes?.length) return null;
  return (
    <ul className={cn("grid gap-1 text-xs text-muted-foreground", className)} data-testid="timemachine-notes">
      {notes.map((n) => (
        <li key={n}>{n}</li>
      ))}
    </ul>
  );
}

/** A small button at the end of a list row (its name is its label; double-clicking it never plays the row). */
export function RowButton({ label, icon: Icon, onClick, disabled, testId }: { label: string; icon: LucideIcon; onClick: () => void; disabled?: boolean; testId?: string }) {
  return (
    <Button
      variant="ghost"
      size="icon"
      className="size-8 shrink-0"
      aria-label={label}
      title={label}
      onClick={(e) => {
        e.stopPropagation();
        onClick();
      }}
      onDoubleClick={(e) => e.stopPropagation()}
      disabled={disabled}
      data-testid={testId}
    >
      <Icon className="size-4" aria-hidden />
    </Button>
  );
}
