"use client";

/**
 * Sonara Time Machine (Phase 41): W1's Overview panels, by server block name. W1 owns this file. The foundation's
 * blocks: `coverage` (how much of your listening Sonara knows, every source's span and what may be incomplete; until
 * the first count is done it says so instead of showing zeros; without any history the "nothing to look back on yet"
 * state), `periods` (the years with listening, a strip of bars into the Timeline) and `jobs` (Time Machine's work in
 * progress); W1's own: `on_this_day` (today's date in earlier years and a few recordings played then) and
 * `suggested_soundtracks` (ready-made soundtracks for well-covered periods, generated only when chosen). Links into
 * other pages appear only once those pages are built.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Hourglass, RefreshCw, Sparkles } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { ItemList } from "@/components/timemachine/shared/item-list";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { listText } from "@/lib/timemachine/coverage";
import { countLabel, formatDay, formatListening, JOB_KIND_LABELS, jobProgressText } from "@/lib/timemachine/format";
import { generatedMixId, isJobAccepted, mixesApi, mixPath, type SuggestedSoundtrack } from "@/lib/timemachine/mixes";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { dateWords, onThisDayEvidence, type OnThisDayBlock } from "@/lib/timemachine/on-this-day";
import type { CoverageBlock, JobsBlock, PeriodsBlock } from "@/lib/timemachine/types";
import { cn } from "@/lib/utils";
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

/** The years with listening as a strip of bars, oldest first, each opening that year on the Timeline. */
function YearsPanel({ data: periods }: OverviewPanelProps<PeriodsBlock>) {
  if (periods.pending || periods.years.length === 0) return null;
  const years = [...periods.years].sort((a, b) => a.year - b.year);
  const max = Math.max(1, ...years.map((y) => y.plays));
  const linked = timeMachinePageBuilt("timeline");
  return (
    <Panel
      title="Years with listening"
      testId="timemachine-years"
      action={
        linked ? (
          <Button asChild variant="ghost" size="sm">
            <Link href="/time-machine/timeline">Open the timeline</Link>
          </Button>
        ) : undefined
      }
    >
      <ol className="scrollbar-thin -mx-1 flex items-end gap-1.5 overflow-x-auto px-1 pb-1" aria-label="Plays per year">
        {years.map((y) => {
          const bar = (
            <>
              <span aria-hidden className="flex h-16 w-full items-end">
                <span className="w-full rounded-t-md bg-chart/70" style={{ height: `${Math.max(6, Math.round((100 * y.plays) / max))}%` }} />
              </span>
              <span className="text-sm font-medium tabular-nums">{y.year}</span>
              <span className="text-xs text-muted-foreground tabular-nums"> · {countLabel(y.plays, "play")}</span>
            </>
          );
          const cls = "grid min-w-[4.5rem] justify-items-center gap-1 rounded-lg px-1.5 py-1.5 text-center";
          return (
            <li key={y.year} className="shrink-0">
              {linked ? (
                <Link href={`/time-machine/timeline?view=year&at=${y.year}`} className={cn(cls, "outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring")}>
                  {bar}
                </Link>
              ) : (
                <span className={cls}>{bar}</span>
              )}
            </li>
          );
        })}
      </ol>
    </Panel>
  );
}

/** On This Day in short: today's date in earlier years, a few of the recordings played then (playable first). */
function OnThisDayPanel({ data, overview }: OverviewPanelProps<OnThisDayBlock>) {
  if (data.years.length === 0 && data.nearby_years.length === 0) return null;
  const linked = timeMachinePageBuilt("onThisDay");
  const years = [...data.years].sort((a, b) => b - a);
  const nearby = [...data.nearby_years].sort((a, b) => b - a);
  return (
    <Panel
      title="On This Day"
      testId="timemachine-on-this-day"
      action={
        linked ? (
          <Button asChild variant="ghost" size="sm">
            <Link href="/time-machine/on-this-day">See every year</Link>
          </Button>
        ) : undefined
      }
    >
      {years.length > 0 ? (
        <p className="text-sm" data-testid="timemachine-on-this-day-summary">
          On {dateWords(data.day)} in {listText(years.map(String))}: {countLabel(data.plays, "play")} of {countLabel(data.recordings, "recording")}.
        </p>
      ) : (
        <p className="text-sm" data-testid="timemachine-on-this-day-summary">
          No plays on this date in earlier years, but some in the days around it.
        </p>
      )}
      {nearby.length > 0 && data.window > 0 && (
        <p className="text-sm text-muted-foreground">
          Within {countLabel(data.window, "day")} of it: {countLabel(data.nearby_plays, "play")} in {listText(nearby.map(String))}.
        </p>
      )}
      {data.featured.length > 0 && (
        <ItemList
          items={data.featured}
          label={`Played on this date in earlier years`}
          contextId={`on-this-day:${overview.today}`}
          numbering="index"
          evidence={(item) => onThisDayEvidence(item, "years")}
          showAlbum={false}
          testId="timemachine-on-this-day-featured"
        />
      )}
    </Panel>
  );
}

function SuggestionCard({ suggestion }: { suggestion: SuggestedSoundtrack }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const make = useMutation({
    mutationFn: () => mixesApi.generate(suggestion.config),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
      const id = generatedMixId(result);
      if (isJobAccepted(result)) toast.success("Making your soundtrack. It’s ready in a moment.");
      if (id) router.push(mixPath(id));
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t make the soundtrack.")),
  });
  const id = `suggestion-${suggestion.key.replace(/[^a-z0-9]+/gi, "-")}`;
  return (
    <li className="grid content-start gap-2 rounded-xl border border-border/70 bg-background/60 p-3">
      <div className="grid gap-0.5">
        <p id={id} className="font-medium">
          {suggestion.name}
        </p>
        <p className="text-xs text-muted-foreground">
          {suggestion.period.label} · {countLabel(suggestion.plays, "play")}
        </p>
      </div>
      <p className="text-sm text-muted-foreground">{suggestion.description}</p>
      <div>
        <Button variant="outline" size="sm" onClick={() => make.mutate()} disabled={make.isPending} aria-describedby={id} data-testid="timemachine-suggestion-make">
          <Sparkles aria-hidden /> {make.isPending ? "Making…" : "Make this soundtrack"}
        </Button>
      </div>
    </li>
  );
}

/** Soundtracks the server suggests for well-covered periods; nothing is generated until one is chosen. */
function SuggestedSoundtracksPanel({ data }: OverviewPanelProps<{ items: SuggestedSoundtrack[] }>) {
  if (!timeMachinePageBuilt("soundtracks") || data.items.length === 0) return null;
  return (
    <Panel
      title="Soundtracks to make"
      testId="timemachine-suggested-soundtracks"
      action={
        <Button asChild variant="ghost" size="sm">
          <Link href="/time-machine/soundtracks/new">Make your own</Link>
        </Button>
      }
    >
      <ul className="grid gap-3 sm:grid-cols-2">
        {data.items.map((s) => (
          <SuggestionCard key={s.key} suggestion={s} />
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
          <li key={j.job_id}>
            <div className="grid gap-0.5" role="status">
              <span className="font-medium">{JOB_KIND_LABELS[j.kind] ?? j.kind}</span>
              <span className="text-muted-foreground">{jobProgressText(j)}</span>
            </div>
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
  on_this_day: panel<OnThisDayBlock>(OnThisDayPanel),
  suggested_soundtracks: panel<{ items: SuggestedSoundtrack[] }>(SuggestedSoundtracksPanel),
};
