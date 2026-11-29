"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Inbox, X } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { flowApi, flowKeys } from "@/lib/flow/api";
import type { FlowApproval } from "@/lib/flow/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { FlowShell } from "./flow-shell";
import { noteFlowError, useNoteFlowError } from "./flow-status";
import { APPROVALS_POLL_MS } from "./use-approvals";

type Decision = "approve" | "reject";

/**
 * Decided approvals may carry their outcome (`state`, `decided_by`, `decided_at`, `note`); they're shown when the
 * server sends them and left out otherwise.
 */
type ApprovalWithOutcome = FlowApproval & {
  state?: "pending" | "approved" | "rejected" | "expired" | string;
  decided_by?: { id: string; name: string } | null;
  decided_at?: string | null;
  note?: string | null;
};

const OUTCOMES: Record<string, { label: string; tone: Tone }> = {
  pending: { label: "Waiting", tone: "warning" },
  approved: { label: "Approved", tone: "good" },
  rejected: { label: "Rejected", tone: "bad" },
  expired: { label: "Expired", tone: "neutral" },
};

function DecideDialog({ approval, decision, onClose }: { approval: FlowApproval; decision: Decision; onClose: () => void }) {
  const queryClient = useQueryClient();
  const noteId = useId();
  const [note, setNote] = useState("");
  const decide = useMutation({
    mutationFn: () => flowApi.decide(approval.id, decision, note.trim() || undefined),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["flow", "approvals"] });
      void queryClient.invalidateQueries({ queryKey: flowKeys.execution(approval.execution_id) });
      void queryClient.invalidateQueries({ queryKey: ["flow", "executions"] });
      toast.success(decision === "approve" ? `Approved: “${approval.workflow.name}” carries on` : `Rejected: “${approval.workflow.name}” takes its “rejected” path`);
      onClose();
    },
    onError: (error) => {
      noteFlowError(error);
      toast.error(errorMessage(error, "Couldn’t record your decision."));
    },
  });
  const approve = decision === "approve";
  return (
    <Dialog open onOpenChange={(open) => !open && !decide.isPending && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="flow-decide-dialog">
        <DialogHeader>
          <DialogTitle>{approve ? "Approve" : "Reject"} “{approval.node_label}”?</DialogTitle>
          <DialogDescription>
            In “{approval.workflow.name}”. {approve ? "The workflow continues on its “approved” path." : "The workflow continues on its “rejected” path instead."}
          </DialogDescription>
        </DialogHeader>
        {approval.message && <p className="rounded-xl border bg-muted/40 p-3 text-sm whitespace-pre-wrap text-pretty">{approval.message}</p>}
        <div className="grid gap-1.5">
          <label htmlFor={noteId} className="text-sm font-medium">
            Note <span className="font-normal text-muted-foreground">(optional)</span>
          </label>
          <Textarea id={noteId} value={note} onChange={(e) => setNote(e.target.value)} maxLength={1000} rows={3} placeholder="Why, for the run history" />
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={decide.isPending}>
            Cancel
          </Button>
          <Button variant={approve ? "default" : "destructive"} onClick={() => decide.mutate()} disabled={decide.isPending}>
            {approve ? <Check aria-hidden /> : <X aria-hidden />} {decide.isPending ? "Saving…" : approve ? "Approve" : "Reject"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** `fromPendingList`: it came from the waiting list, so it is pending even without a `state`. */
function ApprovalCard({ approval, fromPendingList, onDecide }: { approval: ApprovalWithOutcome; fromPendingList: boolean; onDecide: (decision: Decision) => void }) {
  const outcome = approval.state ? OUTCOMES[approval.state] : undefined;
  // Without a state on the "All" list, only an approval you can still decide is known to be waiting.
  const pending = approval.state ? approval.state === "pending" : fromPendingList || approval.can_decide;
  return (
    <li className="grid min-w-0 gap-2 p-4" data-testid="flow-approval" data-approval-id={approval.id}>
      <div className="flex min-w-0 flex-wrap items-start gap-3">
        <div className="grid min-w-0 flex-1 gap-0.5">
          <p className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{approval.node_label}</span>
            {outcome && <ToneBadge tone={outcome.tone}>{outcome.label}</ToneBadge>}
          </p>
          <p className="text-sm text-muted-foreground">
            <Link href={`/flow/${approval.workflow.id}`} className="underline-offset-4 hover:underline">
              {approval.workflow.name}
            </Link>
            {" · "}
            <Link href={`/flow/runs/${approval.execution_id}`} className="underline-offset-4 hover:underline">
              its execution
            </Link>
          </p>
        </div>
        {pending && approval.can_decide && (
          <div className="flex gap-2">
            <Button size="sm" variant="outline" onClick={() => onDecide("reject")} aria-label={`Reject ${approval.node_label} in ${approval.workflow.name}`}>
              <X aria-hidden /> Reject
            </Button>
            <Button size="sm" onClick={() => onDecide("approve")} aria-label={`Approve ${approval.node_label} in ${approval.workflow.name}`}>
              <Check aria-hidden /> Approve
            </Button>
          </div>
        )}
      </div>
      {approval.message && <p className="text-sm whitespace-pre-wrap text-pretty">{approval.message}</p>}
      <p className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
        <span title={formatDateTime(approval.requested_at)}>Requested {formatRelativeTime(approval.requested_at)}</span>
        {approval.expires_at && (
          <span title={formatDateTime(approval.expires_at)}>
            {pending ? "Expires" : "Deadline"} {formatRelativeTime(approval.expires_at)} ({formatDateTime(approval.expires_at)})
          </span>
        )}
        {approval.decided_by && (
          <span>
            Decided by {approval.decided_by.name}
            {approval.decided_at ? ` ${formatRelativeTime(approval.decided_at)}` : ""}
          </span>
        )}
        {pending && !approval.can_decide && <span>Waiting for someone else to decide</span>}
      </p>
      {approval.note && <p className="text-xs text-muted-foreground">Note: {approval.note}</p>}
    </li>
  );
}

function ApprovalList() {
  const params = useSearchParams();
  const router = useRouter();
  const tab = params.get("tab") === "all" ? "all" : "pending";
  const approvals = useQuery({
    queryKey: flowKeys.approvals(tab),
    queryFn: () => flowApi.approvals(tab),
    refetchInterval: tab === "pending" ? APPROVALS_POLL_MS : false,
  });
  useNoteFlowError(approvals.error);
  const [deciding, setDeciding] = useState<{ approval: FlowApproval; decision: Decision } | null>(null);
  const items = (approvals.data?.items ?? []) as ApprovalWithOutcome[];
  return (
    <div className="grid min-w-0 gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Tabs value={tab} onValueChange={(v) => router.replace(v === "all" ? "/flow/approvals?tab=all" : "/flow/approvals", { scroll: false })}>
          <TabsList aria-label="Which approvals">
            <TabsTrigger value="pending" data-testid="approvals-tab-pending">
              Waiting
            </TabsTrigger>
            <TabsTrigger value="all" data-testid="approvals-tab-all">
              All
            </TabsTrigger>
          </TabsList>
        </Tabs>
        <p className="max-w-xl text-sm text-muted-foreground">
          An Approval step pauses its workflow until someone allowed to decide approves or rejects it. Nothing is held while it waits; when it expires, the workflow takes
          its “expired” path.
        </p>
      </div>
      {approvals.isPending ? (
        <ListSkeleton rows={3} />
      ) : approvals.isError ? (
        <ErrorState error={approvals.error} title="Couldn’t load approvals" onRetry={() => void approvals.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Inbox}
          title={tab === "pending" ? "Nothing waiting for a decision" : "No approval requests yet"}
          description="When a workflow reaches an Approval step meant for you, it shows here and you get a notification."
        />
      ) : (
        <ul className="divide-y rounded-2xl border bg-card" aria-label={tab === "pending" ? "Approvals waiting" : "Approval requests"} data-testid="flow-approvals">
          {items.map((a) => (
            <ApprovalCard key={a.id} approval={a} fromPendingList={tab === "pending"} onDecide={(decision) => setDeciding({ approval: a, decision })} />
          ))}
        </ul>
      )}
      {deciding && <DecideDialog approval={deciding.approval} decision={deciding.decision} onClose={() => setDeciding(null)} />}
    </div>
  );
}

/** `/flow/approvals`: workflows waiting for a person's decision. */
export function FlowApprovalsPage() {
  return (
    <FlowShell title="Approvals" description="Workflows waiting for someone to say yes or no before they act." testId="flow-approvals-page">
      <ApprovalList />
    </FlowShell>
  );
}
