"use client";

/**
 * Sonara Time Machine (Phase 41): the first Overview (`/time-machine`), built by the foundation from the blocks the
 * server sends (`GET /timemachine/overview`): how much of your listening Sonara knows (coverage, with every source's
 * span and what may be incomplete), the years with activity, and Time Machine's jobs in progress. Blocks other areas
 * add are shown by W1 once their pages exist; a block that isn't sent is never shown as empty. Until the first count
 * of your history is done the coverage says so instead of showing zeros. Pin Time Machine to the sidebar here.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Hourglass, Pin, PinOff, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { countLabel, formatDay, formatListening, JOB_KIND_LABELS, jobProgressText } from "@/lib/timemachine/format";
import type { CoverageBlock, JobsBlock, Overview, PeriodsBlock } from "@/lib/timemachine/types";
import { TimeMachineOff } from "./time-machine-shell";

/** The block of that name, when the server sent it. */
export function block<T>(overview: Overview, name: string): T | null {
  const found = overview.blocks.find((b) => b.name === name);
  return found ? (found.data as T) : null;
}

/** Pin Time Machine to the sidebar (`page:time-machine`), or unpin it. */
function PinButton({ pinned }: { pinned: boolean }) {
  const queryClient = useQueryClient();
  const toggle = useMutation({
    mutationFn: async () => {
      if (pinned) return workspaceApi.unpin("page:time-machine");
      await workspaceApi.addItem("page:time-machine");
      return workspaceApi.pin("page:time-machine");
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.overview });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success(pinned ? "Time Machine unpinned from the sidebar" : "Time Machine pinned to the sidebar");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the sidebar.")),
  });
  return (
    <Button variant="outline" onClick={() => toggle.mutate()} disabled={toggle.isPending} data-testid="timemachine-pin">
      {pinned ? <PinOff aria-hidden /> : <Pin aria-hidden />} {pinned ? "Unpin from sidebar" : "Pin to sidebar"}
    </Button>
  );
}

function RebuildButton() {
  const queryClient = useQueryClient();
  const rebuild = useMutation({
    mutationFn: () => timeMachineApi.rebuild(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.overview });
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.jobs });
      toast.success("Time Machine is counting your listening history again");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start counting again.")),
  });
  return (
    <Button variant="ghost" size="sm" onClick={() => rebuild.mutate()} disabled={rebuild.isPending} data-testid="timemachine-rebuild">
      <RefreshCw aria-hidden /> Count again
    </Button>
  );
}

function Panel({ title, action, children, testId }: { title: string; action?: React.ReactNode; children: React.ReactNode; testId: string }) {
  const id = `${testId}-title`;
  return (
    <section aria-labelledby={id} className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" data-testid={testId}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={id} className="text-base font-semibold tracking-tight">
          {title}
        </h3>
        {action}
      </div>
      {children}
    </section>
  );
}

function CoveragePanel({ coverage, building }: { coverage: CoverageBlock; building: boolean }) {
  const counts = coverage.counts;
  const known = coverage.first_day && coverage.last_day;
  return (
    <Panel title="What Sonara knows" testId="timemachine-coverage" action={!coverage.pending && !building ? <RebuildButton /> : undefined}>
      {known ? (
        <p className="text-sm">
          From your first known listen on <strong>{formatDay(coverage.first_day, "long")}</strong> to your last on{" "}
          <strong>{formatDay(coverage.last_day, "long")}</strong>.
        </p>
      ) : (
        <p className="text-sm text-muted-foreground">There’s no listening history yet. Play something, or import your history from another service.</p>
      )}
      {coverage.pending ? (
        known && (
          <p className="text-sm text-muted-foreground" data-testid="timemachine-coverage-pending">
            Time Machine is counting your listening history. The numbers appear here once it’s done; everything else already works.
          </p>
        )
      ) : (
        counts && (
          <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-3" data-testid="timemachine-coverage-counts">
            <div>
              <dt className="text-muted-foreground">Plays</dt>
              <dd className="text-lg font-semibold tabular-nums">{counts.plays.toLocaleString("en-US")}</dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Listening time</dt>
              <dd className="text-lg font-semibold tabular-nums">{formatListening(counts.listened_ms)}</dd>
            </div>
            {counts.unknown_duration > 0 && (
              <div>
                <dt className="text-muted-foreground">Plays without a known length</dt>
                <dd className="text-lg font-semibold tabular-nums">{counts.unknown_duration.toLocaleString("en-US")}</dd>
              </div>
            )}
          </dl>
        )
      )}
      {coverage.sources.length > 0 && (
        <ul className="grid gap-1.5 text-sm" aria-label="Sources" data-testid="timemachine-sources">
          {coverage.sources.map((s) => (
            <li key={s.key} className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span className="font-medium">{s.name}</span>
              <span className="text-muted-foreground">
                {formatDay(s.first_day)} – {formatDay(s.last_day)}
              </span>
              {!coverage.pending && <span className="text-muted-foreground">· {countLabel(s.plays, "play")}</span>}
              {!s.included && <ToneBadge tone="neutral">Left out by your settings</ToneBadge>}
            </li>
          ))}
        </ul>
      )}
      {coverage.aggregate_only.plays > 0 && (
        <p className="text-sm text-muted-foreground" data-testid="timemachine-aggregate-only">
          Imported play counts without dates: {countLabel(coverage.aggregate_only.plays, "play")} of {countLabel(coverage.aggregate_only.recordings, "recording")}. They’re never spread over periods.
        </p>
      )}
      {coverage.warnings.length > 0 && (
        <ul className="grid gap-1 text-sm" aria-label="What may be incomplete" data-testid="timemachine-warnings">
          {coverage.warnings.map((w) => (
            <li key={w.code} className="text-muted-foreground">
              {w.message}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function YearsPanel({ periods }: { periods: PeriodsBlock }) {
  if (periods.pending || periods.years.length === 0) return null;
  return (
    <Panel title="Years with listening" testId="timemachine-years">
      <ul className="flex flex-wrap gap-2">
        {periods.years.map((y) => (
          <li key={y.year} className="rounded-lg border px-3 py-1.5 text-sm">
            <span className="font-medium tabular-nums">{y.year}</span>
            <span className="text-muted-foreground"> · {countLabel(y.plays, "play")}</span>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function JobsPanel({ jobs }: { jobs: JobsBlock }) {
  if (jobs.active.length === 0) return null;
  return (
    <Panel title="In progress" testId="timemachine-jobs">
      <ul className="grid gap-2 text-sm">
        {jobs.active.map((j) => (
          <li key={j.job_id} className="grid gap-0.5" role="status">
            <span className="font-medium">{JOB_KIND_LABELS[j.kind] ?? j.kind}</span>
            <span className="text-muted-foreground">{jobProgressText(j)}</span>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

export function TimeMachineOverview() {
  const overview = useQuery({ queryKey: timeMachineKeys.overview, queryFn: timeMachineApi.overview, retry: retryUnlessDisabled });
  if (overview.isPending) return <ListSkeleton rows={4} />;
  if (overview.isError) {
    const reason = disabledReason(overview.error);
    if (reason) return <TimeMachineOff reason={reason} />;
    return <ErrorState error={overview.error} title="Couldn’t load Time Machine" onRetry={() => void overview.refetch()} />;
  }
  const data = overview.data;
  const coverage = block<CoverageBlock>(data, "coverage");
  const periods = block<PeriodsBlock>(data, "periods");
  const jobs = block<JobsBlock>(data, "jobs");
  const building = Boolean(jobs?.active.some((j) => j.kind === "aggregate"));
  const empty = coverage !== null && !coverage.first_day;
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-overview">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold tracking-tight">Overview</h2>
        <PinButton pinned={data.pinned} />
      </div>
      {empty ? (
        <EmptyState
          icon={Hourglass}
          title="Nothing to look back on yet"
          description="Time Machine shows your listening through the years. Play some music, or import your listening history in the Migration center."
        />
      ) : (
        coverage && <CoveragePanel coverage={coverage} building={building} />
      )}
      {periods && <YearsPanel periods={periods} />}
      {jobs && <JobsPanel jobs={jobs} />}
    </div>
  );
}
