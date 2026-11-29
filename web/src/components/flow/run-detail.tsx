"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CircleCheck, CircleDashed, CircleX, Hourglass, LoaderCircle, MinusCircle, RotateCcw, Square, Workflow } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { canManageFlow, canSeeFlow } from "@/lib/flow/flow-access";
import { canRetryExecution, formatMs, isExecutionActive, reasonLabel } from "@/lib/flow/run-states";
import { hasOutput, isApprovalStep, itemLabel, simulatedText, stepTiming, wouldSentence } from "@/lib/flow/steps";
import type { FlowExecution, FlowStep, FlowStepState } from "@/lib/flow/types";
import { cn } from "@/lib/utils";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { FlowShell } from "./flow-shell";
import { noteFlowError, useNoteFlowError } from "./flow-status";
import { JsonViewer } from "./json-viewer";
import { ExecutionStateChip, StepStateChip, TestBadge } from "./state-chip";

const POLL_MS = 2500;

const STEP_ICONS: Record<FlowStepState, { icon: typeof CircleCheck; className: string }> = {
  pending: { icon: CircleDashed, className: "text-muted-foreground" },
  running: { icon: LoaderCircle, className: "text-brand motion-safe:animate-spin" },
  waiting: { icon: Hourglass, className: "text-brand" },
  completed: { icon: CircleCheck, className: "text-success" },
  failed: { icon: CircleX, className: "text-destructive" },
  skipped: { icon: MinusCircle, className: "text-muted-foreground" },
  cancelled: { icon: Square, className: "text-muted-foreground" },
};

function When({ at, prefix }: { at: string; prefix: string }) {
  return (
    <span title={formatDateTime(at)}>
      {prefix} {formatRelativeTime(at)} <span className="text-muted-foreground">({formatDateTime(at)})</span>
    </span>
  );
}

function StepItem({ step }: { step: FlowStep }) {
  const { icon: Icon, className } = STEP_ICONS[step.state] ?? STEP_ICONS.pending;
  const would = simulatedText(step);
  const timing = stepTiming(step);
  const item = itemLabel(step.item_index);
  const approvalStep = isApprovalStep(step);
  return (
    <li className="relative grid min-w-0 gap-1.5 pb-5 pl-9 last:pb-0" data-testid="flow-step" data-state={step.state}>
      {/* The line joining the steps */}
      <span className="absolute top-6 bottom-0 left-[0.6875rem] w-px bg-border [li:last-child>&]:hidden" aria-hidden />
      <Icon className={cn("absolute top-0.5 left-0 size-6 rounded-full bg-card p-0.5", className)} aria-hidden />
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <span className="min-w-0 font-medium break-words">{step.label || step.node_id}</span>
        <StepStateChip state={step.state} />
        {step.attempt > 1 && <span className="rounded-full border px-2 py-px text-xs text-muted-foreground">Attempt {step.attempt}</span>}
        {item && (
          <span className="rounded-full border px-2 py-px text-xs text-muted-foreground" title={`For Each item index ${step.item_index}`}>
            {item}
          </span>
        )}
        {step.simulated && <span className="rounded-full border border-dashed px-2 py-px text-xs text-muted-foreground">Simulated</span>}
      </div>
      <p className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
        <span className="font-mono">{step.node_type}</span>
        {step.started_at && <span title={formatDateTime(step.started_at)}>Started {formatRelativeTime(step.started_at)}</span>}
        {step.duration_ms !== null && <span>Took {formatMs(step.duration_ms)}</span>}
      </p>
      {step.simulated && (
        <p className="text-sm text-pretty" data-testid="flow-step-would">
          {would ? (
            <>
              <span className="text-muted-foreground">Would </span>
              {wouldSentence(would)}
            </>
          ) : (
            <span className="text-muted-foreground">Simulated: nothing was changed.</span>
          )}
        </p>
      )}
      {step.state === "waiting" && (
        <p className="flex flex-wrap gap-x-3 gap-y-0.5 text-sm" data-testid="flow-step-waiting">
          {approvalStep && (
            <span>
              Waiting for someone to approve.{" "}
              <Link href="/flow/approvals" className="font-medium underline underline-offset-4">
                Approvals
              </Link>
            </span>
          )}
          {step.retrying && <span>Failed; it’s tried again automatically.</span>}
          {timing?.wakes && <When at={timing.wakes} prefix={step.retrying ? "Tries again" : step.node_type === "logic.wait_until" ? "Checks again" : "Wakes"} />}
          {timing?.expires && <When at={timing.expires} prefix={approvalStep ? "Expires" : "Gives up"} />}
          {!approvalStep && !timing && <span className="text-muted-foreground">Waiting; no worker is held while it waits.</span>}
        </p>
      )}
      {step.error && (
        <div className="grid gap-0.5 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-sm" role="note" data-testid="flow-step-error">
          <p className="font-mono text-xs text-destructive">{step.error.code}</p>
          <p className="text-pretty">{step.error.message}</p>
        </div>
      )}
      {hasOutput(step.output) && (
        <details className="group/output min-w-0">
          <summary className="w-fit cursor-pointer rounded-sm text-xs font-medium text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
            Output
          </summary>
          <JsonViewer value={step.output} className="mt-1.5" label={`Output of ${step.label || step.node_id}`} />
        </details>
      )}
    </li>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="contents">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

function Summary({ execution }: { execution: FlowExecution }) {
  const children = execution.children ?? [];
  const reason = reasonLabel(execution.reason);
  return (
    <section className="grid gap-4 rounded-2xl border bg-card p-5" aria-label="About this execution" data-testid="flow-run-summary">
      <div className="flex flex-wrap items-center gap-2">
        <ExecutionStateChip state={execution.state} className="text-sm" />
        {execution.test && <TestBadge />}
        {reason && <span className="text-sm text-muted-foreground">{reason}</span>}
      </div>
      {execution.test && <p className="text-sm text-muted-foreground">A test run: actions only described what they would do, waits were skipped, and nothing it did counts toward limits or starts other workflows.</p>}
      <dl className="grid gap-x-6 gap-y-1.5 text-sm sm:grid-cols-[auto_1fr]">
        <Fact label="Workflow">
          <Link href={`/flow/${execution.workflow.id}`} className="underline-offset-4 hover:underline">
            {execution.workflow.name}
          </Link>{" "}
          <span className="text-muted-foreground">· {execution.version > 0 ? `version ${execution.version}` : "the draft"}</span>
        </Fact>
        <Fact label="Trigger">{execution.trigger.label}</Fact>
        <Fact label="Started">{execution.started_at ? formatDateTime(execution.started_at) : "Not started"}</Fact>
        {execution.finished_at && <Fact label="Finished">{formatDateTime(execution.finished_at)}</Fact>}
        {execution.duration_ms !== null && <Fact label={execution.finished_at ? "Took" : "Going for"}>{formatMs(execution.duration_ms)}</Fact>}
        {/* The time limit counts only running time: waits and approvals are left out. */}
        {typeof execution.running_ms === "number" && execution.duration_ms !== null && execution.duration_ms - execution.running_ms >= 1000 && (
          <Fact label="Running time">
            {formatMs(execution.running_ms)} <span className="text-muted-foreground">(without waits and approvals)</span>
          </Fact>
        )}
        <Fact label="Steps">
          {execution.steps_total.toLocaleString("en-US")}
          {execution.steps_failed > 0 && <span className="text-destructive"> · {execution.steps_failed.toLocaleString("en-US")} failed</span>}
        </Fact>
        {execution.depth > 0 && <Fact label="Depth">{execution.depth} (started by another workflow’s action)</Fact>}
        {execution.parent_execution_id && (
          <Fact label="Started by">
            <Link href={`/flow/runs/${execution.parent_execution_id}`} className="underline underline-offset-4" data-testid="flow-run-parent">
              The parent execution
            </Link>
          </Fact>
        )}
        {children.length > 0 && (
          <Fact label="Started">
            <ul className="grid gap-0.5" data-testid="flow-run-children">
              {children.map((c) => (
                <li key={c.id} className="flex flex-wrap items-center gap-2">
                  <Link href={`/flow/runs/${c.id}`} className="underline underline-offset-4">
                    {c.workflow.name}
                  </Link>
                  <ExecutionStateChip state={c.state} />
                </li>
              ))}
            </ul>
          </Fact>
        )}
        <Fact label="Correlation">
          <span className="inline-flex items-center gap-1 font-mono text-xs">
            {execution.correlation_id}
            <CopyButton value={execution.correlation_id} label="Copy" className="h-6 px-2 text-xs" />
          </span>
        </Fact>
      </dl>
    </section>
  );
}

function Actions({ execution }: { execution: FlowExecution }) {
  const user = useCurrentUser();
  const router = useRouter();
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  // Cancel and Retry need run access to the workflow (or managing Flow); the server checks too.
  const workflow = useQuery({ queryKey: flowKeys.workflow(execution.workflow.id), queryFn: () => flowApi.get(execution.workflow.id), retry: false, staleTime: 60_000 });
  const allowed = Boolean(workflow.data?.can_run) || canManageFlow(user);
  const retry = useMutation({
    mutationFn: () => flowApi.retry(execution.id),
    onSuccess: (next) => {
      void queryClient.invalidateQueries({ queryKey: ["flow", "executions"] });
      toast.success("Started again with the same trigger, on the current version");
      router.push(`/flow/runs/${next.id}`);
    },
    onError: (error) => {
      noteFlowError(error);
      toast.error(errorMessage(error, "Couldn’t retry the execution."));
    },
  });
  const cancel = async () => {
    try {
      const next = await flowApi.cancel(execution.id);
      queryClient.setQueryData(flowKeys.execution(execution.id), next);
      void queryClient.invalidateQueries({ queryKey: ["flow", "executions"] });
      toast.success("Cancelling: waiting steps stop now, a running step finishes first");
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t cancel the execution."));
      throw error;
    }
  };
  if (!allowed) return null;
  const active = isExecutionActive(execution.state);
  const retryable = canRetryExecution(execution.state) && !execution.test;
  if (!active && !retryable) return null;
  return (
    <>
      {active && (
        <Button variant="outline" onClick={() => setConfirming(true)} data-testid="flow-run-cancel">
          <Square aria-hidden /> Cancel
        </Button>
      )}
      {retryable && (
        <Button variant="outline" onClick={() => retry.mutate()} disabled={retry.isPending} data-testid="flow-run-retry">
          <RotateCcw aria-hidden /> {retry.isPending ? "Starting…" : "Retry"}
        </Button>
      )}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Cancel this execution?"
        description="Steps that are pending, waiting or awaiting approval stop at once. A step that’s running finishes first. Changes already made stay."
        confirmLabel="Cancel execution"
        destructive
        onConfirm={cancel}
      />
    </>
  );
}

/** `/flow/runs/[runId]`: one execution, with every step. Refreshes while it's still going. */
export function FlowRunPage({ runId }: { runId: UUID }) {
  const user = useCurrentUser();
  const execution = useQuery({
    queryKey: flowKeys.execution(runId),
    queryFn: () => flowApi.execution(runId),
    enabled: canSeeFlow(user),
    refetchInterval: (query) => (query.state.data && isExecutionActive(query.state.data.state) ? POLL_MS : false),
  });
  useNoteFlowError(execution.error);
  const e = execution.data;
  return (
    <FlowShell
      title={e ? e.workflow.name : "Execution"}
      description={
        e ? (
          <Link href={`/flow/${e.workflow.id}/runs`} className="inline-flex items-center gap-1 underline-offset-4 hover:underline">
            <ArrowLeft className="size-3.5" aria-hidden /> All runs of this workflow
          </Link>
        ) : undefined
      }
      actions={e ? <Actions execution={e} /> : undefined}
      testId="flow-run-page"
    >
      {execution.isPending ? (
        <div className="grid gap-4">
          <Skeleton className="h-48 rounded-2xl" />
          <Skeleton className="h-64 rounded-2xl" />
        </div>
      ) : execution.isError ? (
        <ErrorState error={execution.error} title="Couldn’t load the execution" onRetry={() => void execution.refetch()} />
      ) : (
        e && (
          <div className="grid gap-4">
            <Summary execution={e} />
            <section className="grid gap-3 rounded-2xl border bg-card p-5" aria-labelledby="flow-steps-title">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 id="flow-steps-title" className="text-base font-semibold tracking-tight">
                  Steps
                </h2>
                {isExecutionActive(e.state) && (
                  <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground" role="status">
                    <LoaderCircle className="size-3.5 motion-safe:animate-spin" aria-hidden /> Updating while it runs
                  </span>
                )}
              </div>
              {e.steps.length === 0 ? (
                <p className="flex items-center gap-2 text-sm text-muted-foreground">
                  <Workflow className="size-4" aria-hidden />
                  {e.state === "skipped" ? "It didn’t start, so no step ran." : "No step has run yet."}
                </p>
              ) : (
                <ol className="grid" aria-label="Steps in order" data-testid="flow-steps">
                  {e.steps.map((s) => (
                    <StepItem key={s.id} step={s} />
                  ))}
                </ol>
              )}
            </section>
            {hasOutput(e.variables) && (
              <section className="grid gap-3 rounded-2xl border bg-card p-5" aria-labelledby="flow-vars-title">
                <h2 id="flow-vars-title" className="text-base font-semibold tracking-tight">
                  Variables
                </h2>
                <p className="-mt-1 text-xs text-muted-foreground">Values at the end of the execution. Secrets are never shown.</p>
                <JsonViewer value={e.variables} label="Variables" />
              </section>
            )}
          </div>
        )
      )}
    </FlowShell>
  );
}
