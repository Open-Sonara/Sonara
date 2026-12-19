"use client";

/**
 * Sonara Insights (Phase 43, 58.38): a report as it was made, or what a dashboard showed at one moment: a document to read
 * and to print. Its numbers stay as they were counted then.
 */
import { ArrowLeft, Download, EllipsisVertical, FileText, ListMusic, ListPlus, Printer } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Progress } from "@/components/ui/progress";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import type { ChartSelection } from "@/lib/insights/chart";
import type { FilterNode, InsightsQuery } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { sizeOf, widthsOnTwo } from "@/lib/insights/w4/dashboard";
import { spanText } from "@/lib/insights/w4/periods";
import { isGone } from "@/lib/insights/w4/problems";
import { countedDifferently, listsTracks } from "@/lib/insights/w4/report";
import type { ReportRun, RunForOthers, RunWidget } from "@/lib/insights/w4/types";
import { runActive, useRun, useRunJob, useStartReport } from "@/lib/insights/w4/use-reports";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import { type Behind, BehindSheet } from "../behind/behind-sheet";
import { CELL, cellSpan, GRID } from "../dashboards/grid";
import { WidgetBody } from "../dashboards/widget-body";
import { ExportDialog } from "../export-dialog";
import { ExplainButton, explainedBy } from "../methodology";
import { Note, PageAccessNeeded } from "../parts";
import { PlaylistDialog, useCanMakePlaylists } from "../playlist-dialog";
import { ShareSlot } from "../share-slot";
import "../print.css";
import { ProblemNote, runHref, RunMenu, runTarget } from "./run-parts";

/** `back`: the page above it. */
export function RunPage({ id, back }: { id: string; back: { href: string; label: string } }) {
  const found = useRun(id);
  if (found.isPending)
    return (
      <LoadingRegion label="Loading the report">
        <ListSkeleton rows={5} />
      </LoadingRegion>
    );
  const { error } = found;
  // Also when it was open already and then taken back: what it said goes with it
  if (!found.data || isGone(error) || (isApiError(error) && error.status === 403)) {
    if (isApiError(error) && error.status === 403 && error.details?.missing) return <PageAccessNeeded permission={[error.details.missing].flat().join(", ")} />;
    if (isGone(error))
      return (
        <EmptyState
          icon={FileText}
          title="This report isn’t there"
          description="It was deleted or taken back, or it isn’t yours. A newer one may be in your list."
          action={
            <Button asChild variant="outline">
              <Link href="/insights/reports">All reports</Link>
            </Button>
          }
        />
      );
    return <ErrorState error={error} title="Couldn’t load the report" onRetry={() => void found.refetch()} />;
  }
  return <Document key={id} run={found.data} back={back} />;
}

function Document({ run, back }: { run: ReportRun; back: { href: string; label: string } }) {
  const router = useRouter();
  const canCreate = useInsightsStatus().data?.can_create ?? false;
  const [behind, setBehind] = useState<Behind | null>(null);
  const who = run.owner?.display_name || run.owner?.username;
  const byId = new Map(run.widgets.map((w) => [w.id, w]));
  const sections = run.sections.map((s) => ({ ...s, widgets: s.widgets.flatMap((w) => byId.get(w) ?? []) })).filter((s) => s.widgets.length);
  return (
    <article data-print-root className="grid min-w-0 content-start gap-6" aria-labelledby="run-title" data-testid="report-document" data-status={run.status}>
      <header className="grid min-w-0 gap-3">
        <Link href={back.href} className="inline-flex min-h-6 items-center gap-1.5 justify-self-start rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring print:hidden">
          <ArrowLeft className="size-4 shrink-0 rtl:rotate-180" aria-hidden />
          <span className="min-w-0 break-words" dir="auto">
            {back.label}
          </span>
        </Link>
        <div className="flex min-w-0 flex-wrap items-start justify-between gap-x-4 gap-y-3">
          <div className="grid min-w-0 gap-1">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <h2 id="run-title" className="min-w-0 text-2xl font-semibold tracking-tight break-words" dir="auto">
                {run.title}
              </h2>
              {run.scope === "administrative" && <Badge variant="outline">Administrative</Badge>}
              {run.keep && <Badge variant="outline">Kept</Badge>}
            </div>
            {run.period && <p>{spanText(run.period)}</p>}
            <p className="text-sm text-pretty text-muted-foreground">
              {run.status === "ready" ? "Made" : "Begun"} {formatDateTime(run.finished_at ?? run.created_at)}
              {run.dashboard_id && ", from a dashboard"}
              {!run.own && who && (
                <>
                  {" "}
                  by <bdi>{who}</bdi>
                </>
              )}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 print:hidden">
            {run.status === "ready" && sections.length > 0 && (
              <Button variant="outline" onClick={() => window.print()} data-testid="run-print">
                <Printer aria-hidden /> Print
              </Button>
            )}
            {run.own && run.status === "ready" && sections.length > 0 && <ShareSlot target={runTarget(run)} />}
            <RunMenu run={run} mine={run.own} variant="outline" onGone={() => router.replace(back.href)} />
          </div>
        </div>
      </header>

      {runActive(run) ? (
        <Making run={run} />
      ) : run.status !== "ready" ? (
        <Failed run={run} />
      ) : (
        <>
          {!run.own && who && sections.length > 0 && (
            <Note testId="run-from-other">
              These are numbers of <bdi>{who}</bdi> as others may see them: private sessions and what <bdi>{who}</bdi> hides aren’t in them.
            </Note>
          )}
          {run.own && run.for_others && <OthersRead others={run.for_others} />}
          {countedDifferently(run) && <Note testId="run-older-count">Some things are counted differently now, so these numbers can differ from a newer report’s.</Note>}
          {run.warnings.length > 0 && (
            <Note testId="run-warnings">
              <p>{run.warnings.length === 1 ? "One part couldn’t be made. The others are right." : `${run.warnings.length} parts couldn’t be made. The others are right.`}</p>
              <ul className="mt-1 grid list-disc gap-0.5 pl-5">
                {run.warnings.map((w, i) => (
                  <li key={i}>
                    {w.title && <span dir="auto">{w.title}: </span>}
                    {w.message}
                  </li>
                ))}
              </ul>
            </Note>
          )}
          {sections.length === 0 ? (
            <EmptyState
              icon={FileText}
              title={run.own ? "There is nothing in it" : "Nothing in this one can be shown to others"}
              description={run.own ? "None of its widgets had an answer." : "Everything in it rests on what only its owner sees, such as taste, ratings or private sessions."}
            />
          ) : (
            sections.map((section, i) => {
              const title = section.title.trim();
              const onTwo = widthsOnTwo(section.widgets.map((w) => ({ size: w.size ?? undefined })));
              return (
                <section key={i} aria-label={title || (sections.length > 1 ? `Part ${i + 1}` : "What it says")} className="@container grid min-w-0 gap-3">
                  {title && (
                    <h3 className="text-lg font-semibold tracking-tight break-words" dir="auto">
                      {title}
                    </h3>
                  )}
                  <div className={GRID}>
                    {section.widgets.map((widget, n) => (
                      <article
                        key={widget.id}
                        aria-label={widget.title || "Text"}
                        className={cn(CELL, widget.type === "text" && "rounded-none border-0 bg-transparent p-0 md:p-0")}
                        style={cellSpan({ size: widget.size ?? undefined }, onTwo[n])}
                        data-testid={`run-widget-${widget.id}`}
                      >
                        <RunCard run={run} widget={widget} level={title ? 4 : 3} canCreate={canCreate} onBehind={setBehind} />
                      </article>
                    ))}
                  </div>
                </section>
              );
            })
          )}
        </>
      )}
      {behind && <BehindSheet behind={behind} onClose={() => setBehind(null)} />}
    </article>
  );
}

/** The question of a widget for exactly the days it was about then: "last week" would be another one by now. */
function askedThen(widget: RunWidget): InsightsQuery | null {
  if (!widget.query || !widget.result) return null;
  const { from, to } = widget.result.period;
  return { ...widget.query, period: { from, to } };
}

function RunCard({ run, widget, level, canCreate, onBehind }: { run: ReportRun; widget: RunWidget; level: 3 | 4; canCreate: boolean; onBehind: (behind: Behind) => void }) {
  const [open, setOpen] = useState<"export" | "playlist" | null>(null);
  const playlists = useCanMakePlaylists().any && listsTracks(widget.result);
  const question = run.own ? askedThen(widget) : null;
  const metrics = widget.result?.columns.filter((c) => c.kind === "metric") ?? [];
  const column = metrics.find((c) => c.key === widget.metric) ?? metrics[0];
  const select = (selection: ChartSelection) => {
    const drill = (selection.drill ?? null) as FilterNode | null;
    if (question && (drill || !question.dimensions?.length)) onBehind({ title: selection.label, question, drill, from: widget.title === selection.label ? undefined : widget.title });
  };
  const file = canCreate && widget.result !== null;
  const actions = widget.type === "text" ? undefined : (
    <div className="-mt-1 -mr-1.5 flex items-center print:hidden">
      <ExplainButton term={widget.result && column ? explainedBy(String(widget.result.query.dataset), column) : null} label={column?.label ?? widget.title} className="size-7" />
      {(question || playlists || file) && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon-sm" className="text-muted-foreground" aria-label={`More about “${widget.title}”`} data-testid="widget-menu">
              <EllipsisVertical aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-56">
            {question && (
              <DropdownMenuItem onSelect={() => onBehind({ title: widget.title, question, drill: null })}>
                <ListMusic aria-hidden /> What is behind this
              </DropdownMenuItem>
            )}
            {playlists && (
              <DropdownMenuItem onSelect={() => setOpen("playlist")}>
                <ListPlus aria-hidden /> Make a playlist
              </DropdownMenuItem>
            )}
            {file && (
              <DropdownMenuItem onSelect={() => setOpen("export")}>
                <Download aria-hidden /> Save as a file
              </DropdownMenuItem>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </div>
  );
  return (
    <>
      <WidgetBody
        widget={{ type: widget.type, title: widget.title, size: sizeOf({ size: widget.size ?? undefined }), options: { metric: widget.metric, text: widget.text, note: widget.note } }}
        answer={widget}
        level={level}
        actions={actions}
        onSelect={question ? select : undefined}
      />
      {open === "playlist" && <PlaylistDialog source={{ run_id: run.id, widget: widget.id }} name={run.period ? `${widget.title}, ${run.period.label}` : widget.title} onClose={() => setOpen(null)} />}
      {open === "export" && widget.type !== "text" && (
        <ExportDialog
          ask={{ kind: "report", run_id: run.id, widget: widget.id }}
          result={widget.result ?? undefined}
          chart={widget.type === "module" ? undefined : { type: widget.type, metric: widget.metric ?? undefined }}
          name={widget.title}
          onClose={() => setOpen(null)}
        />
      )}
    </>
  );
}

/** For the owner: what the people who got this run read of it. */
function OthersRead({ others }: { others: RunForOthers }) {
  return (
    <section aria-labelledby="run-others" className="grid gap-2 rounded-xl border p-4 text-sm print:hidden" data-testid="run-for-others" data-open={others.open || undefined}>
      <h3 id="run-others" className="font-semibold">
        What others read
      </h3>
      <p className="max-w-prose text-pretty text-muted-foreground">
        {others.open
          ? "The people who got this one read numbers that were counted again for them, as others may see them."
          : "Nobody else can open this one any more: you hid or deleted something since that it still counts. The next one is right again."}
      </p>
      {others.left_out.length > 0 && (
        <div className="grid gap-1">
          <p className="font-medium">Parts they don’t have</p>
          <ul className="grid list-disc gap-0.5 pl-5">
            {others.left_out.map((l) => (
              <li key={l.widget}>
                <span dir="auto">{l.title}</span>: <span className="text-muted-foreground">{l.message}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {others.hidden.length > 0 && (
        <div className="grid gap-1">
          <p className="font-medium">Not in their numbers</p>
          <ul className="grid list-disc gap-0.5 pl-5 text-muted-foreground">
            {others.hidden.map((h) => (
              <li key={h}>{h}</li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function Making({ run }: { run: ReportRun }) {
  const job = useRunJob(run.job_id).data;
  return (
    <div role="status" className="grid gap-3 rounded-xl border p-4 text-sm" data-testid="run-making">
      <p className="font-medium">{run.status === "queued" ? "Waiting to be made" : "Being made"}</p>
      <Progress value={job?.percent ?? 0} aria-label="How much of the report is made" />
      <p className="text-pretty text-muted-foreground">You can leave this page. It goes on without you, and the report is in your list when it’s done.</p>
    </div>
  );
}

function Failed({ run }: { run: ReportRun }) {
  const router = useRouter();
  const canCreate = useInsightsStatus().data?.can_create ?? false;
  const start = useStartReport((next) => router.push(runHref(next)));
  const reportId = run.own && canCreate ? run.report_id : null;
  const again = reportId && (
    <Button size="sm" variant="outline" onClick={() => start.mutate({ id: reportId })} disabled={start.isPending}>
      {start.isPending ? "Starting…" : "Make it again"}
    </Button>
  );
  if (run.error) return <ProblemNote problem={run.error}>{again}</ProblemNote>;
  return <EmptyState title={run.status === "cancelled" ? "Making this one was stopped" : "This one couldn’t be made"} action={again || undefined} />;
}
