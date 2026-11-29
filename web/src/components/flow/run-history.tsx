"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ArrowLeft, History } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { LoadMore } from "@/components/library/cards";
import { SelectField } from "@/components/ui/fields";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { canManageFlow, canSeeFlow } from "@/lib/flow/flow-access";
import { flattenExecutionPages, HISTORY_PAGE_SIZE, historyHref, nextExecutionCursor, parseStateFilter, type StateFilter } from "@/lib/flow/run-history";
import { EXECUTION_STATES, executionPollInterval, executionStateLabel, formatMs, reasonLabel } from "@/lib/flow/run-states";
import type { FlowExecutionSummary } from "@/lib/flow/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { FlowShell } from "./flow-shell";
import { useNoteFlowError } from "./flow-status";
import { ExecutionStateChip, TestBadge } from "./state-chip";

const FILTER_OPTIONS: { value: StateFilter; label: string }[] = [{ value: "all", label: "Every state" }, ...EXECUTION_STATES.map((s) => ({ value: s, label: executionStateLabel(s) }))];

export function ExecutionRow({ execution, showWorkflow }: { execution: FlowExecutionSummary; showWorkflow: boolean }) {
  const reason = reasonLabel(execution.reason);
  return (
    <li className="relative grid min-w-0 gap-1 p-4" data-testid="execution-row" data-state={execution.state}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <ExecutionStateChip state={execution.state} />
        <Link
          href={`/flow/runs/${execution.id}`}
          className="min-w-0 truncate rounded-sm font-medium outline-none after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          {showWorkflow ? execution.workflow.name : execution.trigger.label}
        </Link>
        {execution.test && <TestBadge />}
        {execution.depth > 0 && (
          <span className="rounded-full border px-2 py-px text-xs text-muted-foreground" title="Started by another workflow’s action">
            Depth {execution.depth}
          </span>
        )}
      </div>
      <p className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
        {showWorkflow && <span>{execution.trigger.label}</span>}
        <span title={formatDateTime(execution.started_at)}>{execution.started_at ? `Started ${formatRelativeTime(execution.started_at)}` : "Not started"}</span>
        {execution.duration_ms !== null && <span>Took {formatMs(execution.duration_ms)}</span>}
        <span className="tabular-nums">
          {execution.steps_total.toLocaleString("en-US")} {execution.steps_total === 1 ? "step" : "steps"}
          {execution.steps_failed > 0 && <span className="text-destructive"> · {execution.steps_failed.toLocaleString("en-US")} failed</span>}
        </span>
        <span>{execution.version > 0 ? `Version ${execution.version}` : "Draft"}</span>
      </p>
      {reason && <p className="text-xs text-muted-foreground">{reason}</p>}
    </li>
  );
}

function ExecutionHistory({ workflowId }: { workflowId?: UUID }) {
  const user = useCurrentUser();
  const params = useSearchParams();
  const router = useRouter();
  const state = parseStateFilter(params.get("state"));
  const path = workflowId ? `/flow/${workflowId}/runs` : "/flow/runs";
  const executions = useInfiniteQuery({
    queryKey: flowKeys.executions(workflowId ?? "all", state),
    queryFn: ({ pageParam }) => flowApi.executions({ workflow_id: workflowId, state: state === "all" ? undefined : state, limit: HISTORY_PAGE_SIZE, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: nextExecutionCursor,
    refetchInterval: (query) => executionPollInterval(flattenExecutionPages(query.state.data?.pages).map((e) => e.state)),
  });
  useNoteFlowError(executions.error);
  const items = flattenExecutionPages(executions.data?.pages);
  const filtered = state !== "all";
  return (
    <div className="grid min-w-0 gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-muted-foreground">
          {workflowId ? "Every execution of this workflow, newest first." : canManageFlow(user) ? "Every workflow’s executions on this server, newest first." : "Executions of the workflows you can see, newest first."}{" "}
          Finished ones are kept for a while, failures longer.
        </p>
        <SelectField aria-label="Show executions in this state" className="w-48" value={state} onValueChange={(v) => router.replace(historyHref(path, v), { scroll: false })} options={FILTER_OPTIONS} />
      </div>
      {executions.isPending ? (
        <ListSkeleton rows={5} />
      ) : executions.isError ? (
        <ErrorState error={executions.error} title="Couldn’t load the run history" onRetry={() => void executions.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={History}
          title={filtered ? `No ${executionStateLabel(state).toLowerCase()} executions` : "No executions yet"}
          description={filtered ? "Choose another state, or every state." : "Each time a workflow starts, by trigger, schedule or by hand, its execution shows here with every step."}
        />
      ) : (
        <>
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Executions" data-testid="execution-list">
            {items.map((e) => (
              <ExecutionRow key={e.id} execution={e} showWorkflow={!workflowId} />
            ))}
          </ul>
          <LoadMore hasMore={Boolean(executions.hasNextPage)} loading={executions.isFetchingNextPage} onLoad={() => void executions.fetchNextPage()} label="Load older executions" />
        </>
      )}
    </div>
  );
}

/** `/flow/runs`: the executions you can see (all of them for people who manage Flow). */
export function FlowRunsPage() {
  return (
    <FlowShell title="Runs" description="What your workflows did, step by step." testId="flow-runs-page">
      <ExecutionHistory />
    </FlowShell>
  );
}

/** `/flow/[id]/runs`: one workflow's executions. */
export function WorkflowRunsPage({ workflowId }: { workflowId: UUID }) {
  const user = useCurrentUser();
  const workflow = useQuery({ queryKey: flowKeys.workflow(workflowId), queryFn: () => flowApi.get(workflowId), enabled: canSeeFlow(user), retry: false });
  const name = workflow.data?.name;
  return (
    <FlowShell
      title={name ? `Runs of “${name}”` : "Runs"}
      description={
        <Link href={`/flow/${workflowId}`} className="inline-flex items-center gap-1 underline-offset-4 hover:underline">
          <ArrowLeft className="size-3.5" aria-hidden /> {name ? "Open the workflow" : "Back to the workflow"}
        </Link>
      }
      testId="workflow-runs-page"
    >
      <ExecutionHistory workflowId={workflowId} />
    </FlowShell>
  );
}
