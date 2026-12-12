"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, FileDown, History, MoreHorizontal, PauseCircle, PencilRuler, Play, PlayCircle, Settings2, Share2, Trash2, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { workflowRowActions } from "@/lib/flow/flow-access";
import { downloadFlowFile } from "@/lib/flow/flow-file";
import { manualTriggerEntity } from "@/lib/flow/manual";
import { originLabel, reasonLabel } from "@/lib/flow/run-states";
import type { FlowWarning, FlowWorkflowSummary } from "@/lib/flow/types";
import { formatRelativeTime } from "@/lib/utils/format";
import { noteFlowError } from "./flow-status";
import { FlowOptionsDialog } from "./options-dialog";
import { RunWorkflowDialog } from "./run-dialog";
import { FlowShareDialog } from "./share-dialog";
import { ExecutionStateChip } from "./state-chip";
import { RecycleBinNote } from "@/components/vault/recovery/bin-note";

type Dialog = "run" | "share" | "options" | "delete" | null;

/**
 * Static warnings (workflows that could start each other in a loop, starts loop prevention skipped). The list gives
 * their number; the messages are read when the person opens them.
 */
function Warnings({ workflow }: { workflow: FlowWorkflowSummary }) {
  const [open, setOpen] = useState(false);
  const count = workflow.warnings ?? 0;
  const warnings = useQuery({ queryKey: flowKeys.warnings(workflow.id), queryFn: () => flowApi.warnings(workflow.id), enabled: open && count > 0, staleTime: 60_000, retry: false });
  if (count === 0) return null;
  const items = warnings.data?.items ?? [];
  return (
    <div className="grid gap-1" data-testid="workflow-warnings">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="inline-flex w-fit items-center gap-1.5 rounded-md text-xs font-medium text-[color-mix(in_oklab,var(--warning)_80%,black)] outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring dark:text-warning"
      >
        <TriangleAlert className="size-3.5 shrink-0" aria-hidden />
        {count === 1 ? "1 warning" : `${count.toLocaleString("en-US")} warnings`}
        <span className="sr-only"> for {workflow.name}</span>
      </button>
      {open && (warnings.isPending ? <p className="text-xs text-muted-foreground">Loading…</p> : warnings.isError ? <p className="text-xs text-destructive">Couldn’t load the warnings.</p> : null)}
      {open && items.length > 0 && <WarningList workflow={workflow} items={items} />}
    </div>
  );
}

function WarningList({ workflow, items }: { workflow: FlowWorkflowSummary; items: FlowWarning[] }) {
  return (
    <ul className="grid gap-1" aria-label={`Warnings for ${workflow.name}`}>
      {items.map((w, i) => (
        <li key={`${w.kind}:${i}`} className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/10 px-2.5 py-1.5 text-xs text-pretty">
          <TriangleAlert className="mt-px size-3.5 shrink-0" aria-hidden />
          <span>
            {w.message}
            {w.workflows.length > 0 && (
              <>
                {" "}
                (
                {w.workflows.map((o, j) => (
                  <span key={`${o.id}:${j}`}>
                    {j > 0 && ", "}
                    {o.name ? (
                      <Link href={`/flow/${o.id}`} className="underline underline-offset-2">
                        {o.name}
                      </Link>
                    ) : (
                      "another person’s workflow"
                    )}
                  </span>
                ))}
                )
              </>
            )}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** `showScope`: say which workflows are shared or the system's (on lists that mix kinds). */
export function WorkflowRow({ workflow, showOwner, showScope = false }: { workflow: FlowWorkflowSummary; showOwner: boolean; showScope?: boolean }) {
  const user = useCurrentUser();
  const router = useRouter();
  const queryClient = useQueryClient();
  const actions = workflowRowActions(user, workflow);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  // Whether "Run" applies depends on the published version's trigger: read it when the menu opens.
  const detail = useQuery({ queryKey: flowKeys.workflow(workflow.id), queryFn: () => flowApi.get(workflow.id), enabled: menuOpen && actions.run, staleTime: 30_000 });
  const manual = detail.data ? manualTriggerEntity(detail.data.published) : undefined;
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: flowKeys.lists });
    void queryClient.invalidateQueries({ queryKey: flowKeys.workflow(workflow.id) });
  };
  const fail = (fallback: string) => (error: unknown) => {
    noteFlowError(error);
    toast.error(errorMessage(error, fallback));
  };

  const toggle = useMutation({
    mutationFn: (enabled: boolean) => flowApi.update(workflow.id, { enabled }),
    onSuccess: (saved) => {
      refresh();
      toast.success(saved.enabled ? `“${workflow.name}” is on` : `“${workflow.name}” is off`);
    },
    onError: fail("Couldn’t change whether it’s on."),
  });
  const suspend = useMutation({
    mutationFn: () => (workflow.suspended ? flowApi.resume(workflow.id) : flowApi.suspend(workflow.id)),
    onSuccess: (saved) => {
      refresh();
      toast.success(saved.suspended ? `“${workflow.name}” is suspended: it won’t start until it’s resumed` : `“${workflow.name}” is resumed`);
    },
    onError: fail("Couldn’t change the suspension."),
  });
  const duplicate = useMutation({
    mutationFn: () => flowApi.duplicate(workflow.id),
    onSuccess: (copy) => {
      refresh();
      toast.success(`Made “${copy.name}”. It’s off until you enable it.`, { action: { label: "Open", onClick: () => router.push(`/flow/${copy.id}`) } });
    },
    onError: fail("Couldn’t duplicate the workflow."),
  });
  const exportFile = useMutation({
    mutationFn: () => flowApi.exportFile(workflow.id),
    onSuccess: (file) => {
      downloadFlowFile(file, workflow.name);
      toast.success("Exported. Secrets and your own playlists, webhooks and devices aren’t in the file.");
    },
    onError: fail("Couldn’t export the workflow."),
  });
  const remove = async () => {
    try {
      await flowApi.remove(workflow.id);
      queryClient.removeQueries({ queryKey: flowKeys.workflow(workflow.id) });
      void queryClient.invalidateQueries({ queryKey: flowKeys.lists });
      toast.success(`“${workflow.name}” deleted`);
    } catch (error) {
      fail("Couldn’t delete the workflow.")(error);
      throw error;
    }
  };

  const origin = originLabel(workflow.origin);
  const last = workflow.last_execution;
  const unpublished = workflow.version === null;
  const switchHint = unpublished ? "Publish a version first" : !actions.toggle ? "You can’t change this workflow" : undefined;
  return (
    <li className="grid min-w-0 gap-2 p-4" data-testid="workflow-row" data-workflow-id={workflow.id}>
      <div className="flex min-w-0 items-start gap-3">
        <div className="grid min-w-0 flex-1 gap-1">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <Link href={`/flow/${workflow.id}`} className="min-w-0 truncate rounded-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
              {workflow.name}
            </Link>
            {showScope && workflow.scope === "shared" && <ToneBadge tone="neutral">{workflow.owner?.id === user.id ? "Shared by you" : "Shared"}</ToneBadge>}
            {showScope && workflow.scope === "system" && <ToneBadge tone="neutral">System</ToneBadge>}
            {workflow.suspended && <ToneBadge tone="bad">Suspended</ToneBadge>}
            {unpublished ? <ToneBadge tone="neutral">Not published yet</ToneBadge> : workflow.has_draft_changes && <ToneBadge tone="warning">Draft changes not published</ToneBadge>}
            {origin && <ToneBadge tone="neutral">{origin}</ToneBadge>}
          </div>
          {workflow.description && <p className="line-clamp-2 text-sm text-muted-foreground text-pretty">{workflow.description}</p>}
          <p className="text-xs text-muted-foreground">
            {workflow.trigger_summary ?? "No trigger yet"}
            {showOwner && workflow.owner ? ` · by ${workflow.owner.name}` : ""}
            {workflow.version !== null ? ` · version ${workflow.version}` : ""}
          </p>
        </div>
        <Switch
          checked={workflow.enabled}
          disabled={!actions.toggle || unpublished || toggle.isPending}
          onCheckedChange={(on) => toggle.mutate(on)}
          aria-label={`${workflow.name} is on`}
          title={switchHint}
          className="mt-0.5"
          data-testid="workflow-enabled"
        />
        <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon-sm" aria-label={`Actions for ${workflow.name}`} data-testid="workflow-actions">
              <MoreHorizontal aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-52">
            <DropdownMenuItem asChild>
              <Link href={`/flow/${workflow.id}`}>
                <PencilRuler aria-hidden /> {workflow.can_edit ? "Open editor" : "Open"}
              </Link>
            </DropdownMenuItem>
            {actions.run && manual !== null && (
              <DropdownMenuItem disabled={manual === undefined} onSelect={() => setDialog("run")}>
                <Play aria-hidden /> {manual === undefined ? "Run (checking…)" : "Run…"}
              </DropdownMenuItem>
            )}
            <DropdownMenuItem asChild>
              <Link href={`/flow/${workflow.id}/runs`}>
                <History aria-hidden /> History
              </Link>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            {actions.duplicate && (
              <DropdownMenuItem disabled={duplicate.isPending} onSelect={() => duplicate.mutate()}>
                <Copy aria-hidden /> Duplicate
              </DropdownMenuItem>
            )}
            {actions.export && (
              <DropdownMenuItem disabled={exportFile.isPending} onSelect={() => exportFile.mutate()}>
                <FileDown aria-hidden /> Export
              </DropdownMenuItem>
            )}
            {actions.share && (
              <DropdownMenuItem onSelect={() => setDialog("share")}>
                <Share2 aria-hidden /> Share…
              </DropdownMenuItem>
            )}
            {actions.options && (
              <DropdownMenuItem onSelect={() => setDialog("options")}>
                <Settings2 aria-hidden /> Settings…
              </DropdownMenuItem>
            )}
            {actions.suspend && (
              <DropdownMenuItem disabled={suspend.isPending} onSelect={() => suspend.mutate()}>
                {workflow.suspended ? <PlayCircle aria-hidden /> : <PauseCircle aria-hidden />} {workflow.suspended ? "Resume" : "Suspend"}
              </DropdownMenuItem>
            )}
            {actions.remove && (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem variant="destructive" onSelect={() => setDialog("delete")}>
                  <Trash2 aria-hidden /> Delete…
                </DropdownMenuItem>
              </>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {workflow.suspended && (
        <p className="text-xs text-destructive" data-testid="workflow-suspended-reason">
          {(reasonLabel(workflow.suspended_reason) ?? "Suspended").replace(/[.!]+$/, "")}. It won’t start until it’s resumed.
        </p>
      )}
      <Warnings workflow={workflow} />
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
        {last ? (
          <Link href={`/flow/runs/${last.id}`} className="inline-flex items-center gap-1.5 rounded-sm outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
            <span>Last run</span>
            <ExecutionStateChip state={last.state} />
            <span>{formatRelativeTime(last.started_at)}</span>
          </Link>
        ) : (
          <span>Never run</span>
        )}
        <span className="tabular-nums">
          {workflow.runs_24h.toLocaleString("en-US")} {workflow.runs_24h === 1 ? "run" : "runs"} in 24 h
        </span>
        {workflow.failures_24h > 0 && <span className="text-destructive tabular-nums">{workflow.failures_24h.toLocaleString("en-US")} failed</span>}
      </div>

      {dialog === "run" && <RunWorkflowDialog workflow={workflow} onClose={() => setDialog(null)} />}
      {dialog === "share" && <FlowShareDialog workflow={workflow} onClose={() => setDialog(null)} />}
      {dialog === "options" && <FlowOptionsDialog workflow={workflow} onClose={() => setDialog(null)} />}
      <ConfirmDialog
        open={dialog === "delete"}
        onOpenChange={(open) => !open && setDialog(null)}
        title={`Delete “${workflow.name}”?`}
        description={
          <>
            It stops, and executions that are still going are cancelled.
            <RecycleBinNote />
          </>
        }
        confirmLabel="Delete workflow"
        destructive
        onConfirm={remove}
      />
    </li>
  );
}
