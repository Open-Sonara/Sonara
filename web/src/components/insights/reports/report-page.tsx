"use client";

/**
 * Sonara Insights (Phase 43, 58.38): one report (`/insights/reports/<id>`): the latest one that was made, when and for whom it
 * is made, what is in it, and all the earlier ones. `?run=<id>` opens one of those to read.
 */
import { ArrowLeft, EllipsisVertical, FileText, Pencil, Play } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { SwitchRow } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { nodeText } from "@/lib/insights/filters";
import { COMPARE_LABELS, periodText } from "@/lib/insights/period";
import { useInsightsStatus, useInsightsVocabulary } from "@/lib/insights/use-insights";
import { widgetTitle } from "@/lib/insights/w4/dashboard";
import { useDrafts } from "@/lib/insights/w4/drafts";
import { isGone } from "@/lib/insights/w4/problems";
import { asPage, automaticText } from "@/lib/insights/w4/report";
import { nextTimes, scheduleText, timeText } from "@/lib/insights/w4/schedule";
import type { Report, ReportReceived } from "@/lib/insights/w4/types";
import { useDashboardView } from "@/lib/insights/w4/use-dashboard-view";
import { usePresets } from "@/lib/insights/w4/use-dashboards";
import { useOpener } from "@/components/ui/use-focus-return";
import { runActive, useReport, useReports, useStartReport } from "@/lib/insights/w4/use-reports";
import { useFilterNames } from "@/lib/insights/w4/use-values";
import { formatDateTime } from "@/lib/utils/format";
import { Note } from "../parts";
import { ShareSlot } from "../share-slot";
import { personName, RecipientsDialog, useRecipients } from "./recipients";
import { type ReportDoing, ReportDialogs, ReportMenuItems } from "./report-actions";
import { ReportEditor } from "./report-editor";
import { DeliveryDialog, formatName, ScheduleDialog } from "./report-settings";
import { RunPage } from "./run-page";
import { ProblemNote, runHref, RunList, useAnswerReport } from "./run-parts";

const LINK = "rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";
const REPORTS = "/insights/reports";

export function ReportPage({ id }: { id: string }) {
  const run = useSearchParams().get("run");
  const found = useReport(id);
  // Changes that aren't saved stay on the page, also when the report was deleted meanwhile
  const changing = useDrafts((s) => id in s.drafts);
  if (run) return <RunPage key={run} id={run} back={found.data ? { href: `${REPORTS}/${id}`, label: found.data.name } : { href: REPORTS, label: "All reports" }} />;
  if (found.isPending)
    return (
      <LoadingRegion label="Loading the report">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  const gone = isGone(found.error);
  if (found.data && (!gone || changing)) return <Shown key={found.data.id} report={found.data} stale={found.isError} />;
  if (gone) return <Received id={id} />;
  return <ErrorState error={found.error} title="Couldn’t load the report" onRetry={() => void found.refetch()} />;
}

function BackToAll() {
  return (
    <Link href={REPORTS} className="inline-flex min-h-6 items-center gap-1.5 justify-self-start rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
      <ArrowLeft className="size-4 shrink-0 rtl:rotate-180" aria-hidden /> All reports
    </Link>
  );
}

type Opened = "schedule" | "recipients" | "delivery" | "start";

function Shown({ report, stale }: { report: Report; stale: boolean }) {
  const { id } = report;
  const router = useRouter();
  const canCreate = useInsightsStatus().data?.can_create ?? false;
  const draft = useDrafts((s) => s.drafts[id]);
  const heading = useRef<HTMLHeadingElement>(null);
  const [doing, setDoing] = useState<ReportDoing | null>(null);
  const [open, setOpen] = useState<Opened | null>(null);
  const start = useStartReport((run) => router.push(runHref(run)));
  const making = report.last_run !== null && runActive(report.last_run);
  return (
    <div className="grid min-w-0 content-start gap-8" data-testid="report-page" data-editing={draft ? "" : undefined}>
      <header className="grid min-w-0 gap-3">
        <BackToAll />
        <div className="flex min-w-0 flex-wrap items-start justify-between gap-x-4 gap-y-3">
          <div className="grid min-w-0 gap-1">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <h2 ref={heading} tabIndex={-1} className="min-w-0 text-xl font-semibold tracking-tight break-words outline-none" dir="auto">
                {report.name}
              </h2>
              {report.scope === "administrative" && <Badge variant="outline">Administrative</Badge>}
            </div>
            {report.description && (
              <p className="max-w-prose text-sm text-pretty text-muted-foreground" dir="auto">
                {report.description}
              </p>
            )}
          </div>
          {!draft && canCreate && (
            <div className="flex flex-wrap items-center gap-2">
              {!making && (
                <Button onClick={() => (report.recipients > 0 ? setOpen("start") : start.mutate({ id }))} disabled={start.isPending} data-testid="report-start">
                  <Play aria-hidden /> {start.isPending ? "Starting…" : "Make it now"}
                </Button>
              )}
              <ShareSlot target={{ kind: "report", name: report.name, runId: report.last_good_run?.id ?? null, reportId: id }} />
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="outline" size="icon" aria-label="More about this report" data-testid="report-menu">
                    <EllipsisVertical aria-hidden />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-56">
                  <ReportMenuItems report={report} canCreate={canCreate} start={setDoing} onCopied={(next) => router.push(`${REPORTS}/${next.id}`)} />
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          )}
        </div>
        {stale && <Note>Couldn’t check whether this report changed. It’s shown as it was last loaded.</Note>}
        {!draft && <Latest report={report} canCreate={canCreate} onStart={() => start.mutate({ id })} starting={start.isPending} />}
      </header>

      {draft ? (
        <ReportEditor report={report} draft={draft} onDone={() => requestAnimationFrame(() => heading.current?.focus())} />
      ) : (
        <>
          <Settings report={report} canCreate={canCreate} onOpen={setOpen} />
          <Contents report={report} canCreate={canCreate} onEdit={() => useDrafts.getState().begin({ id, version: report.version, config: asPage(report.config) })} />
          <section aria-labelledby="report-earlier" className="grid min-w-0 gap-3">
            <h3 id="report-earlier" className="text-base font-semibold tracking-tight">
              Made so far
            </h3>
            <RunList of={{ report: id }} mine empty={<EmptyState title="None yet" description={!canCreate ? undefined : report.schedule && report.enabled ? "Make one now, or wait for the next time." : "Make one now, or choose when it’s made by itself."} />} />
          </section>
        </>
      )}

      {open === "schedule" && <ScheduleDialog report={report} onClose={() => setOpen(null)} />}
      {open === "delivery" && <DeliveryDialog report={report} onClose={() => setOpen(null)} />}
      {open === "recipients" && <RecipientsDialog report={report} onClose={() => setOpen(null)} />}
      {open === "start" && <StartDialog report={report} busy={start.isPending} onStart={(deliver) => start.mutate({ id, deliver })} onClose={() => setOpen(null)} />}
      <ReportDialogs
        doing={doing}
        onClose={() => setDoing(null)}
        onDeleted={() => router.replace(REPORTS)}
      />
    </div>
  );
}

/** The latest one to read, or what went wrong with it. */
function Latest({ report, canCreate, onStart, starting }: { report: Report; canCreate: boolean; onStart: () => void; starting: boolean }) {
  const { last_run: last, last_good_run: good, last_error: error } = report;
  if (last && runActive(last))
    return (
      <p role="status" className="text-sm" data-testid="report-making">
        One is being made.{" "}
        <Link href={runHref(last)} className={LINK}>
          See how far it is
        </Link>
      </p>
    );
  const read = good && (
    <Link href={runHref(good)} className={LINK} data-testid="report-latest">
      {good.period?.label ?? "Open it"}
    </Link>
  );
  if (error)
    return (
      <ProblemNote problem={error}>
        {canCreate && (
          <Button size="sm" variant="outline" onClick={onStart} disabled={starting}>
            {starting ? "Starting…" : "Make it again"}
          </Button>
        )}
        {good && <span>The last one that worked: {read}</span>}
      </ProblemNote>
    );
  if (!good) return null;
  return (
    <p className="text-sm">
      Latest: {read}, made {formatDateTime(good.finished_at ?? good.created_at)}
    </p>
  );
}

function Row({ label, children, action }: { label: string; children: ReactNode; action?: ReactNode }) {
  return (
    <div className="grid min-w-0 items-start gap-x-4 gap-y-1 py-3 @md:grid-cols-[9rem_minmax(0,1fr)_auto]">
      <dt className="text-sm font-medium">{label}</dt>
      <dd className="grid min-w-0 gap-0.5 text-sm">{children}</dd>
      {action && <dd className="-my-1 -ml-2.5 @md:ml-0">{action}</dd>}
    </div>
  );
}

function Settings({ report, canCreate, onOpen }: { report: Report; canCreate: boolean; onOpen: (what: Opened) => void }) {
  const zone = useInsightsStatus().data?.timezone ?? "UTC";
  const [now] = useState(() => new Date());
  const { schedule } = report;
  const on = schedule !== null && report.enabled;
  const next = on ? nextTimes(schedule, zone, now) : [];
  const change = (what: Opened, name: string) =>
    canCreate ? (
      <Button variant="ghost" size="sm" onClick={() => onOpen(what)} aria-label={`Change ${name}`} data-testid={`report-change-${what}`}>
        Change
      </Button>
    ) : undefined;
  return (
    <section aria-label="When and for whom" className="@container min-w-0">
      <dl className="grid divide-y border-y">
        <Row label="When it’s made" action={change("schedule", "when it’s made")}>
          <p data-testid="report-schedule">{schedule === null ? "Only when you ask for it." : on ? `${scheduleText(schedule)}.` : `Turned off. Otherwise: ${scheduleText(schedule)}.`}</p>
          {next.length > 0 && (
            <ul aria-label="Next" className="text-pretty text-muted-foreground">
              {next.map((t, i) => (
                <li key={t.getTime()}>
                  {i === 0 && "Next: "}
                  {timeText(t, schedule?.timezone || zone)}
                </li>
              ))}
            </ul>
          )}
        </Row>
        <Row label="Who else gets it" action={change("recipients", "who gets it")}>
          <People report={report} />
        </Row>
        <Row label="How you get it" action={change("delivery", "how you get it")}>
          <p>
            {report.delivery.notify ? "With a notification" : "Without a notification"}
            {report.formats.length > 0 && `, and as ${report.formats.map(formatName).join(", ")}`}.
          </p>
          <p className="text-muted-foreground">{report.keep_runs === 1 ? "Only the latest one is kept." : `The latest ${report.keep_runs} are kept.`}</p>
        </Row>
      </dl>
    </section>
  );
}

function People({ report }: { report: Report }) {
  const found = useRecipients(report.id);
  if (report.recipients === 0) return <p>Nobody.</p>;
  const names = (found.data?.items ?? []).filter((r) => r.status === "active").map((r) => personName(r.user));
  return (
    <>
      <p className="break-words" dir="auto" data-testid="report-people">
        {names.length === 0 ? (report.recipients === 1 ? "One person" : `${report.recipients} people`) : names.length <= 4 ? names.join(", ") : `${names.slice(0, 3).join(", ")} and ${names.length - 3} more`}
      </p>
      <p className="text-pretty text-muted-foreground">They read numbers counted again for them, as others may see them.</p>
    </>
  );
}

const noChange = () => undefined;

/** "About what had just ended when it's made, so now last week. Only: Genre is nightcore." */
function Contents({ report, canCreate, onEdit }: { report: Report; canCreate: boolean; onEdit: () => void }) {
  const { config } = report;
  const presets = usePresets().data;
  const datasets = useInsightsVocabulary().data?.datasets;
  const view = useDashboardView(asPage(config), noChange);
  const { names, waiting } = useFilterNames(view.toolbar.dataset, config.filters ?? null);
  const compare = typeof config.compare === "string" ? `, compared with ${COMPARE_LABELS[config.compare].toLocaleLowerCase()}` : "";
  return (
    <section aria-labelledby="report-contents" className="grid min-w-0 gap-3" data-testid="report-contents">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="report-contents" className="text-base font-semibold tracking-tight">
          What is in it
        </h3>
        {canCreate && (
          <Button variant="outline" size="sm" onClick={onEdit} data-testid="report-edit">
            <Pencil aria-hidden /> Edit
          </Button>
        )}
      </div>
      <p className="text-sm text-pretty">
        {config.period ? `Always about ${periodText(config.period).toLocaleLowerCase()}${compare}.` : `About ${automaticText(report.automatic_period)}${compare}.`}
        {config.filters && view.toolbar.dataset && (
          <>
            {" "}
            Only: <span dir="auto">{nodeText(config.filters, view.toolbar.dataset.fields, names, waiting ? "…" : undefined)}</span>.
          </>
        )}
      </p>
      {report.missing.length > 0 && <Note testId="report-missing">Something its filters name is no longer in your library. Edit the report to choose again.</Note>}
      <ol className="grid list-decimal gap-1 pl-5 text-sm marker:text-muted-foreground">
        {config.widgets.map((w) => (
          <li key={w.id} className="break-words">
            <bdi>{widgetTitle(w, { presets, datasets, titles: report.titles })}</bdi>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** With people who get it, making one now can be for them too, or only for oneself. */
function StartDialog({ report, busy, onStart, onClose }: { report: Report; busy: boolean; onStart: (deliver: boolean) => void; onClose: () => void }) {
  const back = useOpener();
  const [deliver, setDeliver] = useState(false);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md" onCloseAutoFocus={back} data-testid="report-start-dialog">
        <DialogHeader>
          <DialogTitle>Make it now</DialogTitle>
          <DialogDescription>It counts a few seconds to a few minutes, depending on what is in it.</DialogDescription>
        </DialogHeader>
        <SwitchRow
          className="py-0"
          title={report.recipients === 1 ? "Also for the person who gets it" : `Also for the ${report.recipients} people who get it`}
          description={deliver ? "They get a notification, and read numbers counted again for them." : "Only you get this one."}
          control={(c) => <Switch {...c} checked={deliver} onCheckedChange={setDeliver} />}
        />
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => onStart(deliver)} disabled={busy} data-testid="report-start-confirm">
            {busy ? "Starting…" : "Make it"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// --- somebody else's ------------------------------------------------------------------------------------------------------

/** A report that comes from somebody else: what they got of it. */
function Received({ id }: { id: string }) {
  const reports = useReports();
  if (reports.isPending)
    return (
      <LoadingRegion label="Loading the report">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  const found = reports.data?.received.find((r) => r.id === id);
  if (found) return <FromOther report={found} />;
  return (
    <EmptyState
      icon={FileText}
      title="This report isn’t there"
      description="It was deleted, or it isn’t yours."
      action={
        <Button asChild variant="outline">
          <Link href={REPORTS}>All reports</Link>
        </Button>
      }
    />
  );
}

function FromOther({ report }: { report: ReportReceived }) {
  const answer = useAnswerReport();
  const declined = report.status === "declined";
  return (
    <div className="grid min-w-0 content-start gap-6" data-testid="report-received-page">
      <header className="grid min-w-0 gap-3">
        <BackToAll />
        <div className="flex min-w-0 flex-wrap items-start justify-between gap-x-4 gap-y-3">
          <div className="grid min-w-0 gap-1">
            <h2 className="min-w-0 text-xl font-semibold tracking-tight break-words" dir="auto">
              {report.name}
            </h2>
            <p className="text-sm text-pretty text-muted-foreground">
              From <bdi>{personName(report.owner)}</bdi>
              {report.schedule_text ? `. ${report.schedule_text}` : ""}
            </p>
            {report.description && (
              <p className="max-w-prose text-sm text-pretty text-muted-foreground" dir="auto">
                {report.description}
              </p>
            )}
          </div>
          <Button variant="outline" onClick={() => answer.mutate({ id: report.id, name: report.name, accept: declined })} disabled={answer.isPending}>
            {declined ? "Get it again" : "Don’t get it any more"}
          </Button>
        </div>
      </header>
      {declined ? (
        <Note>You declined this report, so you get no new ones.</Note>
      ) : (
        <section aria-labelledby="report-earlier" className="grid min-w-0 gap-3">
          <h3 id="report-earlier" className="text-base font-semibold tracking-tight">
            What you got
          </h3>
          <RunList of={{ report: report.id }} mine={false} empty={<EmptyState title="None yet" description="You get a notification when the next one is there." />} />
        </section>
      )}
    </div>
  );
}
