"use client";

/**
 * Sonara Insights (Phase 43, 58.38): `/insights/reports`: one's reports with when each is made next and how the last one went,
 * those from other people, everything made so far, and what to start a new one from. `?run=<id>` opens one that was made
 * (notifications lead there).
 */
import { useQueryClient } from "@tanstack/react-query";
import { EllipsisVertical, FileText, FileUp, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { reportsApi } from "@/lib/insights/w4/api";
import { draftChanged, useDrafts } from "@/lib/insights/w4/drafts";
import { scheduleText, timeText } from "@/lib/insights/w4/schedule";
import type { ReportList, ReportReceived, ReportSummary } from "@/lib/insights/w4/types";
import { keepReport, runActive, useReports, useStartReport } from "@/lib/insights/w4/use-reports";
import { formatDateTime } from "@/lib/utils/format";
import { ImportDialog } from "../import-dialog";
import { Note } from "../parts";
import { FlowTemplates, NewReport, ReportTemplates, reportHref } from "./new-report";
import { personName } from "./recipients";
import { type ReportDoing, ReportDialogs, ReportMenuItems } from "./report-actions";
import { RunPage } from "./run-page";
import { runHref, RunList, RunState, useAnswerReport } from "./run-parts";

const NAME = "min-w-0 rounded-sm text-sm font-medium break-words outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring";

export function ReportsPage() {
  const run = useSearchParams().get("run");
  const list = useReports();
  if (run) return <RunPage key={run} id={run} back={{ href: "/insights/reports", label: "All reports" }} />;
  if (list.isPending)
    return (
      <LoadingRegion label="Loading your reports">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (!list.data) return <ErrorState error={list.error} title="Couldn’t load your reports" onRetry={() => void list.refetch()} />;
  return <All list={list.data} stale={list.isError} />;
}

function All({ list, stale }: { list: ReportList; stale: boolean }) {
  const client = useQueryClient();
  const router = useRouter();
  const canCreate = useInsightsStatus().data?.can_create ?? false;
  const [making, setMaking] = useState<"new" | "import" | null>(null);
  const [doing, setDoing] = useState<ReportDoing | null>(null);
  const { items, received, limit } = list;
  const full = items.length >= limit;
  const others = new Set(received.map((r) => r.id));
  return (
    <div className="grid min-w-0 gap-8" data-testid="reports-page">
      <section aria-labelledby="reports-title" className="grid min-w-0 gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="reports-title" className="text-xl font-semibold tracking-tight">
            Reports
          </h2>
          {canCreate && (
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" onClick={() => setMaking("import")} disabled={full} data-testid="reports-import">
                <FileUp aria-hidden /> Import
              </Button>
              <Button onClick={() => setMaking("new")} disabled={full} data-testid="reports-new">
                <Plus aria-hidden /> New report
              </Button>
            </div>
          )}
        </div>
        {stale && <Note>Couldn’t check for changes. This is the list as it was last loaded.</Note>}
        {full && <Note>You have as many reports as this server allows ({limit}). Delete one to make another.</Note>}
        {items.length === 0 ? (
          <EmptyState
            icon={FileText}
            title="No reports yet"
            description={canCreate ? "A report keeps the numbers of a period as they were, to read again or print. It can be made by itself, every week for example." : "Making reports needs the insights.use permission."}
          />
        ) : (
          <ul className="grid gap-1" data-testid="reports-list">
            {items.map((r) => (
              <Row key={r.id} report={r} canCreate={canCreate} start={setDoing} />
            ))}
          </ul>
        )}
      </section>
      {received.length > 0 && (
        <Section id="reports-received" title="From others">
          <ul className="grid gap-1" data-testid="reports-received">
            {received.map((r) => (
              <FromOther key={r.id} report={r} />
            ))}
          </ul>
        </Section>
      )}
      <Section id="reports-made" title="Made so far" text="Also what you kept of a dashboard.">
        <RunList of={{}} title mine={(run) => !run.report_id || !others.has(run.report_id)} empty={<p className="text-sm text-muted-foreground">Nothing has been made yet.</p>} />
      </Section>
      {insightsPageBuilt("exports") && (
        <p className="text-sm">
          <Link href="/insights/exports" className="rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
            Files you saved
          </Link>
        </p>
      )}
      {canCreate && <ReportTemplates full={full} />}
      {canCreate && <FlowTemplates />}
      {making === "new" && <NewReport onClose={() => setMaking(null)} />}
      {making === "import" && (
        <ImportDialog
          what="report"
          send={async (ask) => {
            const { report, review } = await reportsApi.importFile(ask);
            if (report) {
              keepReport(client, report);
              router.push(reportHref(report.id));
            }
            return review;
          }}
          onMade={() => {
            setMaking(null);
            toast.success("Imported", { description: "It isn’t made by itself until you turn that on." });
          }}
          onClose={() => setMaking(null)}
        />
      )}
      <ReportDialogs doing={doing} onClose={() => setDoing(null)} />
    </div>
  );
}

function Section({ id, title, text, children }: { id: string; title: string; text?: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="grid min-w-0 gap-3">
      <div className="grid gap-0.5">
        <h3 id={id} className="text-base font-semibold tracking-tight">
          {title}
        </h3>
        {text && <p className="text-sm text-muted-foreground">{text}</p>}
      </div>
      {children}
    </section>
  );
}

function Row({ report: r, canCreate, start }: { report: ReportSummary; canCreate: boolean; start: (doing: ReportDoing) => void }) {
  const router = useRouter();
  const zone = useInsightsStatus().data?.timezone ?? "UTC";
  const draft = useDrafts((s) => s.drafts[r.id]);
  const make = useStartReport((run) => router.push(runHref(run)));
  const last = r.last_run;
  const making = last !== null && runActive(last);
  const when = !r.schedule ? "Made when you ask for it" : r.enabled ? scheduleText(r.schedule) : `Turned off. Otherwise: ${scheduleText(r.schedule)}`;
  return (
    <li className="flex min-w-0 items-start gap-3 rounded-xl px-2 py-2 hover:bg-accent/50" data-testid="report-row">
      <span className="mt-0.5 grid size-9 shrink-0 place-items-center rounded-lg bg-muted text-muted-foreground">
        <FileText className="size-4.5" aria-hidden />
      </span>
      <div className="grid min-w-0 flex-1 gap-0.5">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <Link href={reportHref(r.id)} className={NAME} dir="auto">
            {r.name}
          </Link>
          {r.scope === "administrative" && <Badge variant="outline">Administrative</Badge>}
          {draftChanged(draft) && <Badge variant="outline">Changes not saved</Badge>}
          {last && <RunState run={last} />}
        </div>
        <p className="text-xs text-pretty text-muted-foreground">
          {when}
          {r.enabled && r.next_run_at && `. Next: ${timeText(r.next_run_at, r.schedule?.timezone || zone)}`}
        </p>
        {r.last_good_run && (
          <p className="text-xs text-pretty text-muted-foreground">
            Latest:{" "}
            <Link href={runHref(r.last_good_run)} className="rounded-sm text-foreground underline underline-offset-2 outline-none focus-visible:ring-2 focus-visible:ring-ring">
              {r.last_good_run.period?.label ?? "Open it"}
            </Link>
            , made {formatDateTime(r.last_good_run.finished_at ?? r.last_good_run.created_at)}
          </p>
        )}
        {r.last_error && !making && (
          <p className="text-xs text-pretty" data-testid="report-row-problem">
            {r.last_error.message} {r.last_error.advice}
          </p>
        )}
      </div>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon" aria-label={`More about “${r.name}”`}>
            <EllipsisVertical aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-56">
          <DropdownMenuItem asChild>
            <Link href={reportHref(r.id)}>Open</Link>
          </DropdownMenuItem>
          {canCreate && !making && <DropdownMenuItem onSelect={() => make.mutate({ id: r.id })}>{r.recipients > 0 ? "Make it now, only for you" : "Make it now"}</DropdownMenuItem>}
          <ReportMenuItems report={r} canCreate={canCreate} start={start} />
        </DropdownMenuContent>
      </DropdownMenu>
    </li>
  );
}

function FromOther({ report: r }: { report: ReportReceived }) {
  const answer = useAnswerReport();
  const declined = r.status === "declined";
  return (
    <li className="flex min-w-0 flex-wrap items-start gap-x-3 gap-y-2 rounded-xl px-2 py-2 hover:bg-accent/50" data-testid="report-received">
      <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <Link href={reportHref(r.id)} className={NAME} dir="auto">
            {r.name}
          </Link>
          {r.scope === "administrative" && <Badge variant="outline">Administrative</Badge>}
        </div>
        <p className="text-xs text-pretty text-muted-foreground">
          From <bdi>{personName(r.owner)}</bdi>
          {declined ? ". You declined it, so you get no new ones." : r.schedule_text ? `. ${r.schedule_text}` : ""}
        </p>
        {r.last_run && !declined && (
          <p className="text-xs text-pretty text-muted-foreground">
            Latest:{" "}
            <Link href={runHref(r.last_run)} className="rounded-sm text-foreground underline underline-offset-2 outline-none focus-visible:ring-2 focus-visible:ring-ring">
              {r.last_run.period?.label ?? "Open it"}
            </Link>
          </p>
        )}
      </div>
      <Button variant="outline" size="sm" onClick={() => answer.mutate({ id: r.id, name: r.name, accept: declined })} disabled={answer.isPending} aria-label={declined ? `Get it again: “${r.name}”` : `Don’t get it any more: “${r.name}”`}>
        {declined ? "Get it again" : "Don’t get it any more"}
      </Button>
    </li>
  );
}
