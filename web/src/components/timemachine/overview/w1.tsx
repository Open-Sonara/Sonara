"use client";

/**
 * Sonara Time Machine (Phase 41): W1's Overview panels, by server block name. W1 owns this file. The foundation's
 * blocks: `coverage` (how much of your listening Sonara knows, every source's span and what may be incomplete; until
 * the first count is done it says so instead of showing zeros; without any history the "nothing to look back on yet"
 * state), `periods` (the years with listening) and `jobs` (Time Machine's work in progress). W1's other blocks
 * (`on_this_day`, `suggested_soundtracks`) go here too.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Hourglass, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { countLabel, formatDay, formatListening, JOB_KIND_LABELS, jobProgressText } from "@/lib/timemachine/format";
import type { CoverageBlock, JobsBlock, PeriodsBlock } from "@/lib/timemachine/types";
import { Panel } from "./panel";
import { block, panel, type OverviewPanel, type OverviewPanelProps } from "./types";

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

function CoveragePanel({ data: coverage, overview }: OverviewPanelProps<CoverageBlock>) {
  if (!coverage.first_day) {
    return (
      <EmptyState
        icon={Hourglass}
        title="Nothing to look back on yet"
        description="Time Machine shows your listening through the years. Play some music, or import your listening history in the Migration center."
      />
    );
  }
  const building = Boolean(block<JobsBlock>(overview, "jobs")?.active.some((j) => j.kind === "aggregate"));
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

function YearsPanel({ data: periods }: OverviewPanelProps<PeriodsBlock>) {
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

function JobsPanel({ data: jobs }: OverviewPanelProps<JobsBlock>) {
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

export const PANELS: Record<string, OverviewPanel> = {
  coverage: panel<CoverageBlock>(CoveragePanel),
  periods: panel<PeriodsBlock>(YearsPanel),
  jobs: panel<JobsBlock>(JobsPanel),
};
