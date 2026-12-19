"use client";

/** Sonara Insights (Phase 43, 58.38): what runs of reports look like in lists, and what can be done with one. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { EllipsisVertical } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { reportsApi } from "@/lib/insights/w4/api";
import { spanText } from "@/lib/insights/w4/periods";
import type { ReportProblem, ReportRunSummary } from "@/lib/insights/w4/types";
import { useOpener } from "@/components/ui/use-focus-return";
import { refreshRuns, runActive, useRunChange, useRuns } from "@/lib/insights/w4/use-reports";
import { formatDateTime } from "@/lib/utils/format";
import { ExportDialog } from "../export-dialog";
import { ShareDialog, type ShareTarget } from "../share-dialog";
import { canShare } from "../share-slot";

/** Where a run is read; notifications lead there too. */
export const runHref = (run: Pick<ReportRunSummary, "id" | "report_id">) => `/insights/reports${run.report_id ? `/${run.report_id}` : ""}?run=${run.id}`;

/** What is shared of a run: its numbers as they were counted, or the setup of its report. */
export const runTarget = (run: Pick<ReportRunSummary, "id" | "report_id" | "title">): ShareTarget => ({ kind: "report", name: run.title, runId: run.id, reportId: run.report_id });

/** Only what isn't as it should be gets a word. */
export function RunState({ run }: { run: Pick<ReportRunSummary, "status" | "warnings"> }) {
  if (run.status === "ready") return run.warnings.length ? <ToneBadge tone="warning">{run.warnings.length === 1 ? "One part is missing" : `${run.warnings.length} parts are missing`}</ToneBadge> : null;
  if (runActive(run)) return <ToneBadge tone="neutral">Being made</ToneBadge>;
  return run.status === "failed" ? <ToneBadge tone="bad">Couldn’t be made</ToneBadge> : <ToneBadge tone="neutral">Stopped</ToneBadge>;
}

/** What went wrong, and what helps. */
export function ProblemNote({ problem, children }: { problem: ReportProblem; children?: ReactNode }) {
  return (
    <div className="grid gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm" data-testid="report-problem">
      <p className="font-medium text-pretty">{problem.message}</p>
      {problem.advice && <p className="text-pretty">{problem.advice}</p>}
      {children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </div>
  );
}

/** Runs, the latest first. `title`: say whose they are too (a list of several reports). `mine`: they are one's own. */
export function RunList({ of, title = false, mine, empty }: { of: { report?: string; dashboard?: string }; title?: boolean; mine: boolean | ((run: ReportRunSummary) => boolean); empty: ReactNode }) {
  const runs = useRuns(of);
  if (runs.isPending) return <ListSkeleton rows={3} />;
  if (runs.isError) return <ErrorState error={runs.error} title="Couldn’t load what was made" onRetry={() => void runs.refetch()} />;
  const items = runs.data.pages.flatMap((p) => p.items);
  if (items.length === 0) return empty;
  return (
    <div className="grid gap-2">
      <ul className="grid gap-0.5" data-testid="report-runs">
        {items.map((run) => (
          <RunRow key={run.id} run={run} title={title} mine={typeof mine === "function" ? mine(run) : mine} />
        ))}
      </ul>
      {runs.hasNextPage && (
        <Button variant="outline" size="sm" className="justify-self-start" onClick={() => void runs.fetchNextPage()} disabled={runs.isFetchingNextPage}>
          {runs.isFetchingNextPage ? "Loading…" : "Show earlier ones"}
        </Button>
      )}
    </div>
  );
}

function RunRow({ run, title, mine }: { run: ReportRunSummary; title: boolean; mine: boolean }) {
  const about = run.period ? spanText(run.period) : "";
  return (
    <li className="flex min-w-0 items-center gap-3 rounded-xl px-2 py-2 hover:bg-accent/50" data-testid="report-run" data-status={run.status}>
      <div className="grid min-w-0 flex-1 gap-0.5">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <Link href={runHref(run)} className="min-w-0 rounded-sm text-sm font-medium break-words outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring" dir="auto">
            {title ? run.title : about || run.title}
          </Link>
          <RunState run={run} />
          {run.keep && <Badge variant="outline">Kept</Badge>}
          {title && run.scope === "administrative" && <Badge variant="outline">Administrative</Badge>}
        </div>
        <p className="text-xs text-pretty text-muted-foreground">
          {title && about && `${about}. `}
          {title && run.dashboard_id && "From a dashboard. "}
          {run.status === "ready" ? "Made" : "Begun"} {formatDateTime(run.finished_at ?? run.created_at)}
          {run.error && `. ${run.error.message}`}
        </p>
      </div>
      <RunMenu run={run} mine={mine} open />
    </li>
  );
}

/** Keeping, saving and deleting a run. `open`: also opening and sharing it, where it isn't open already (its page has a button for that). */
export function RunMenu({ run, mine, onGone, open: offerOpen = false, variant = "ghost" }: { run: ReportRunSummary; mine: boolean; onGone?: () => void; open?: boolean; variant?: "ghost" | "outline" }) {
  const [doing, setDoing] = useState<"export" | "share" | "delete" | null>(null);
  const canCreate = useInsightsStatus().data?.can_create ?? false;
  const change = useRunChange(run, onGone);
  const about = run.period ? `${run.title}, ${run.period.label}` : run.title;
  const ready = run.status === "ready";
  if (!offerOpen && !mine && !(ready && canCreate)) return null;
  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant={variant} size="icon" aria-label={`More about “${about}”`} data-testid="run-menu">
            <EllipsisVertical aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-56">
          {offerOpen && (
            <DropdownMenuItem asChild>
              <Link href={runHref(run)}>Open</Link>
            </DropdownMenuItem>
          )}
          {ready && canCreate && <DropdownMenuItem onSelect={() => setDoing("export")}>Save as a file</DropdownMenuItem>}
          {offerOpen && mine && ready && canCreate && canShare() && <DropdownMenuItem onSelect={() => setDoing("share")}>Share</DropdownMenuItem>}
          {mine && canCreate && (
            <>
              {ready && <DropdownMenuItem onSelect={() => change.keep.mutate(!run.keep)}>{run.keep ? "Let it go with older ones" : "Always keep this one"}</DropdownMenuItem>}
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" onSelect={() => setDoing("delete")}>
                {runActive(run) ? "Stop and delete" : "Delete"}
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      {doing === "export" && <ExportDialog ask={{ kind: "report", run_id: run.id }} name={about} people={run.scope === "administrative"} onClose={() => setDoing(null)} />}
      {doing === "share" && <ShareDialog target={runTarget(run)} open onOpenChange={(next) => !next && setDoing(null)} />}
      {doing === "delete" && <DeleteRun run={run} about={about} remove={change.remove} onClose={() => setDoing(null)} />}
    </>
  );
}

function DeleteRun({ run, about, remove, onClose }: { run: ReportRunSummary; about: string; remove: () => Promise<void>; onClose: () => void }) {
  const back = useOpener();
  const active = runActive(run);
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={active ? `Stop making “${about}”?` : `Delete “${about}”?`}
      description={active ? "Nothing of it is kept." : run.report_id ? "Others who got it can’t open it any more either. The report itself stays." : "The dashboard it’s from stays."}
      confirmLabel={active ? "Stop" : "Delete"}
      destructive
      onCloseAutoFocus={back}
      onConfirm={remove}
    />
  );
}

/** Declines a report from somebody else, or takes it after all. */
export function useAnswerReport() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, accept }: { id: string; name: string; accept: boolean }) => reportsApi.answer(id, accept),
    onSuccess: (_, { accept, name }) => {
      refreshRuns(client);
      toast.success(accept ? `You get “${name}” again` : `You don’t get “${name}” any more`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change this.")),
  });
}

/** Nothing made yet, in a list. */
export function NoRuns({ title, description }: { title: string; description?: string }) {
  return <EmptyState title={title} description={description} />;
}
