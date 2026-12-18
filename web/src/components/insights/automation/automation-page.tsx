"use client";

/**
 * Sonara Insights (Phase 43), `/insights/automation`: whether Sonara Flow's workflows do their work: how many runs worked,
 * which workflows and steps fail, and what the runs set in motion. One's own and shared ones, or all of them for those who
 * manage automations. How much time that saves isn't said: nothing recorded tells how long it would take by hand.
 */
import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { ExecutionStateChip, TestBadge } from "@/components/flow/state-chip";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { humanize, reasonLabel } from "@/lib/flow/run-states";
import type { FlowExecutionState } from "@/lib/flow/types";
import { canOpenPage } from "@/lib/insights/nav";
import { keepPeriod } from "@/lib/insights/period";
import { useDataset } from "@/lib/insights/use-insights";
import { withMetrics } from "@/lib/insights/w3/answers";
import type { AutomationPage, AutomationRun } from "@/lib/insights/w3/types";
import { plural, writeValue } from "@/lib/insights/w3/words";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { useSearchParams } from "next/navigation";
import { Chart, type Fact, Facts, KeyNumbers, numbersOf, Reasons, SectionBody, SectionPart, StackedMeasures, TextLink, Warnings } from "../w3/parts";
import { allEmpty, PeriodPage, type PeriodPageContext, Ways } from "../w3/period-page";

type Context = PeriodPageContext<"automation">;
type Data<K extends keyof AutomationPage> = AutomationPage[K] extends { data: infer T } ? NonNullable<T> : never;

/** The answer has twenty; more than these belong to Flow's own list. */
const RECENT = 8;
const RUNS = { of: "runs", home: "automation" } as const;
const GOOD = { success_rate: "up", failures: "down", partial: "down" } as const;

export function AutomationInsights() {
  const all = hasPermission(useCurrentUser(), "flow.manage");
  return (
    <PeriodPage
      page="automation"
      dataset="flow"
      title="Automation"
      name="the automations"
      description={all ? "Whether the workflows of Sonara Flow do their work, and what they set in motion. All of them together." : "Whether your workflows, and those shared with you, do their work, and what they set in motion."}
      manage={{ href: "/flow", label: "Open Flow" }}
      nothing={{
        when: (d) => allEmpty(d.runs, d.workflows, d.steps, d.recent, d.effects),
        title: "No workflow has run yet",
        description: "Numbers appear with the first run. Workflows are made and started in Flow.",
      }}
    >
      {(context) => (
        <>
          <Runs {...context} />
          <Workflows {...context} />
          <Steps {...context} />
          <Recent {...context} />
          <Effects {...context} />
        </>
      )}
    </PeriodPage>
  );
}

function Runs({ data, retry, details }: Context) {
  return (
    <SectionBody section={data.runs} title="the runs" onRetry={retry}>
      {({ total, times, over_time, by_trigger }) => {
        const skipped = Number(total.totals.skipped?.value ?? 0);
        return (
          <div className="grid min-w-0 grid-cols-1 gap-4">
            <KeyNumbers
              testId="automation-numbers"
              items={[
                ...numbersOf(total, ["success_rate", "runs", "failures"], { good: GOOD, coverage: false, href: (m) => (m === "runs" ? details.href("runs", null, { all: true }) : null) }),
                ...numbersOf(times, ["average_time", "longest_time"], { coverage: false }),
              ]}
              note={skipped > 0 ? `${skipped === 1 ? "Once" : plural(skipped, "time")}, a workflow was triggered but didn’t run, for example because it had reached a limit. That doesn’t count as a run.` : undefined}
            />
            <Warnings result={total} />
            <StackedMeasures result={withMetrics(over_time, ["completed", "partial", "failures", "cancelled"])} title="Runs over time" height={240} headingLevel={3} />
            {by_trigger.rows.length > 1 && <Chart type="bar" result={by_trigger} options={{ metric: "runs" }} title="Runs by what started them" headingLevel={3} onSelect={details.open("runs")} />}
          </div>
        );
      }}
    </SectionBody>
  );
}

function Workflows({ data, retry }: Context) {
  if (data.workflows.status === "empty") return null;
  return (
    <Ways<Data<"workflows">>
      title="Workflows"
      testId="automation-workflows"
      section={data.workflows}
      name="the workflows"
      onRetry={retry}
      param="workflows"
      metric="runs"
      type="table"
      ways={[
        { value: "runs", label: "Most runs", result: (d) => d.most_runs },
        { value: "failures", label: "Most failures", result: (d) => (d.most_failures.rows.length > 0 ? withMetrics(d.most_failures, ["failures"]) : null) },
      ]}
      chartTitle={(w) => (w.value === "runs" ? "Workflows with the most runs" : "Workflows that failed most often")}
      open={RUNS}
    />
  );
}

function Steps({ data, retry, details }: Context) {
  if (data.steps.status === "empty") return null;
  return (
    <SectionPart
      title="Steps"
      testId="automation-steps"
      description={
        <>
          Which steps fail, and why. What a step was doing at that moment is in <TextLink href="/flow/runs?state=failed">the failed runs</TextLink>.
        </>
      }
      section={data.steps}
      name="the steps"
      onRetry={retry}
    >
      {({ by_step, by_error, failing }) => (
        <>
          {by_error && by_error.rows.length > 0 && (
            <Reasons
              label="Why steps failed"
              items={by_error.rows.map((r) => ({
                key: `${r.keys.node.id}-${r.keys.error.id}`,
                label: r.keys.error.label,
                advice: r.keys.node.label,
                count: plural(Number(r.values.failed_steps?.value ?? 0), "step"),
                href: r.drill ? details.href("steps", r.drill) : null,
              }))}
            />
          )}
          {by_step && <Chart type="table" result={by_step} title="All steps, the ones that fail most first" href={details.link("steps")} />}
          {failing && (
            <Facts
              label="Steps"
              items={failing.map((s) => ({
                key: s.node,
                label: s.label,
                value: s.failed === 0 ? "None failed" : `${s.failed} failed`,
                note: `${plural(s.steps, "step")}${s.failed ? `, ${writeValue(s.failure_rate, "percent")} of them failed` : ""}`,
              }))}
            />
          )}
        </>
      )}
    </SectionPart>
  );
}

/** The last runs, whatever the period: to look one up, not to count them. */
function Recent({ data, retry }: Context) {
  const triggers = useDataset("flow")?.dimensions.find((d) => d.key === "trigger")?.values;
  if (data.recent.status === "empty") return null;
  return (
    <SectionPart
      title="Last runs"
      testId="automation-recent"
      description={
        <>
          The newest ones, whatever the period. <TextLink href="/flow/runs">All runs</TextLink>
        </>
      }
      section={data.recent}
      name="the last runs"
      onRetry={retry}
    >
      {(runs) => (
        <ul className="min-w-0 divide-y overflow-hidden rounded-2xl border bg-card">
          {runs.slice(0, RECENT).map((run) => (
            <RunRow key={run.id} run={run} startedBy={triggers?.find((t) => t.id === run.started_by)?.label ?? humanize(run.started_by)} />
          ))}
        </ul>
      )}
    </SectionPart>
  );
}

function RunRow({ run, startedBy }: { run: AutomationRun; startedBy: string }) {
  const at = run.finished_at ?? run.started_at;
  const reason = reasonLabel(run.reason);
  return (
    <li>
      <Link href={`/flow/runs/${encodeURIComponent(run.id)}`} className="flex min-w-0 items-center gap-3 px-4 py-3 text-sm outline-none hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset md:px-5" data-testid={`run-${run.id}`}>
        <span className="grid min-w-0 flex-1 gap-0.5">
          <span className="line-clamp-2 font-medium break-words">
            <bdi>{run.workflow || "Deleted workflow"}</bdi>
          </span>
          <span className="text-xs text-pretty text-muted-foreground">
            {[at && formatDateTime(at), startedBy, run.state !== "skipped" && run.running_ms > 0 && `ran ${writeValue(run.running_ms, "latency_ms")}`].filter(Boolean).join(" · ")}
          </span>
          {reason && run.state !== "completed" && <span className="text-xs text-pretty">{reason}</span>}
        </span>
        <span className="flex shrink-0 flex-wrap justify-end gap-1.5">
          {run.test && <TestBadge />}
          <ExecutionStateChip state={run.state as FlowExecutionState} />
        </span>
        <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      </Link>
    </li>
  );
}

function Effects({ data, retry }: Context) {
  const user = useCurrentUser();
  const search = keepPeriod(useSearchParams());
  if (data.effects.status === "empty") return null;
  return (
    <SectionPart
      title="What they set in motion"
      testId="automation-effects"
      description="Downloads and jobs that workflows started in this period, as far as they’re still listed. How much time that saves isn’t known, because nobody measured how long it takes by hand."
      section={data.effects}
      name="what they set in motion"
      onRetry={retry}
    >
      {(e) => {
        const items: Fact[] = [];
        if (e.downloads > 0)
          items.push({
            key: "downloads",
            label: "Downloads",
            value: plural(e.downloads, "download"),
            note: [`${e.downloads_completed} completed`, e.downloads_failed > 0 && `${e.downloads_failed} failed`, e.downloaded_bytes > 0 && `${formatBytes(e.downloaded_bytes)} received`].filter(Boolean).join(", "),
            href: canOpenPage(user, "acquisition") ? `/insights/acquisition${search}` : null,
          });
        if (e.storage_jobs > 0) items.push({ key: "storage", label: "Moving and copying files", value: plural(e.storage_jobs, "job"), note: `${plural(e.storage_files, "file")}, ${formatBytes(e.storage_bytes)}` });
        if (e.quality_jobs > 0) items.push({ key: "quality", label: "Quality checks and changes", value: plural(e.quality_jobs, "job") });
        return <Facts items={items} label="What they set in motion" />;
      }}
    </SectionPart>
  );
}
