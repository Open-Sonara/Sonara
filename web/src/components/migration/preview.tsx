"use client";

/**
 * Sonara Migration (Phase 38), MX: a migration's preview (§54.12) and its approval: what each category would import,
 * what can't be imported and why, the warnings, and every operation that would replace or remove something. Approval
 * quotes the preview the person saw (its fingerprint); a changed or expired preview is made again first.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, RefreshCw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { policyBody, startingPolicy } from "@/lib/migration/automation-choice";
import { type AutomationPolicy, CATEGORY_LABELS, type CategoryEstimate, type JobPreview, type JobView, type MigrationCategory } from "@/lib/migration/types";
import { formatBytes, formatRelativeTime } from "@/lib/utils/format";
import { AutomationChoice } from "./automation-choice";
import { SupportBadge } from "./shared";

function count(value: number | null | undefined): string {
  return value === null || value === undefined ? "Unknown" : value.toLocaleString("en-US");
}

function describe(value: Record<string, unknown>): string {
  const text = value.text ?? value.description ?? value.reason ?? value.operation;
  return typeof text === "string" ? text : JSON.stringify(value);
}

export function PreviewView({ preview }: { preview: JobPreview }) {
  const doc = preview.preview;
  const rows = (Object.entries(doc.categories) as [MigrationCategory, CategoryEstimate][]).filter(([, e]) => !e.unavailable);
  return (
    <div className="grid gap-5" data-testid="migration-preview">
      <p className="text-sm text-muted-foreground">
        A dry run: nothing was imported. {preview.expires_at ? `This preview stays valid until ${formatRelativeTime(preview.expires_at)}.` : ""}
      </p>
      {rows.length > 0 && (
        <div className="min-w-0 overflow-x-auto rounded-xl border [contain:paint] [&>[data-slot=table-container]]:overflow-visible" role="region" aria-label="What each category would import" tabIndex={0}>
          <Table>
            <caption className="sr-only">What each category would import</caption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">What</TableHead>
                <TableHead scope="col">Support</TableHead>
                <TableHead scope="col" className="text-right">
                  Found
                </TableHead>
                <TableHead scope="col" className="text-right">
                  Already in Sonara
                </TableHead>
                <TableHead scope="col" className="text-right">
                  Not found
                </TableHead>
                <TableHead scope="col" className="text-right">
                  To review
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map(([category, e]) => (
                <TableRow key={category}>
                  <TableCell className="font-medium">
                    {CATEGORY_LABELS[category] ?? category}
                    {e.bytes ? <span className="block text-xs text-muted-foreground">{formatBytes(e.bytes)} to transfer</span> : null}
                  </TableCell>
                  <TableCell>
                    <SupportBadge level={e.level} />
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{count(e.records)}</TableCell>
                  <TableCell className="text-right tabular-nums">{count(e.matched)}</TableCell>
                  <TableCell className="text-right tabular-nums">{count(e.unmatched)}</TableCell>
                  <TableCell className="text-right tabular-nums">{count(e.review ?? e.conflicts)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {doc.unsupported.length > 0 && (
        <div className="grid gap-2" data-testid="preview-unsupported">
          <h3 className="text-sm font-semibold">What can’t be imported</h3>
          <ul className="grid gap-1.5 text-sm">
            {doc.unsupported.map((u) => (
              <li key={u.category} className="flex flex-wrap items-baseline gap-2">
                <span className="font-medium">{u.label || CATEGORY_LABELS[u.category]}</span>
                <SupportBadge level={u.level} />
                <span className="text-muted-foreground">{u.reason}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {doc.warnings.length > 0 && (
        <div className="grid gap-2" data-testid="preview-warnings">
          <h3 className="text-sm font-semibold">Warnings</h3>
          <ul className="grid gap-1.5 text-sm">
            {doc.warnings.map((w, i) => (
              <li key={`${w.category}-${i}`} className="flex items-start gap-2">
                <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
                <span>
                  <span className="font-medium">{CATEGORY_LABELS[w.category] ?? w.category}: </span>
                  {w.text}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {doc.destructive.length > 0 && (
        <div className="grid gap-2 rounded-xl border border-destructive/40 bg-destructive/5 p-3" data-testid="preview-destructive">
          <h3 className="text-sm font-semibold">This replaces or removes something</h3>
          <ul className="grid list-disc gap-1 pl-5 text-sm">
            {doc.destructive.map((d, i) => (
              <li key={i}>
                <span className="font-medium">{CATEGORY_LABELS[d.category] ?? d.category}: </span>
                {describe(d)}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/**
 * Approve what the person saw, with what automations may do with the imported data (only what they may choose is
 * offered; letting every automation react needs `migration.manage` and is only ever chosen here). Destructive steps
 * need `migration.manage` and an explicit confirmation.
 */
export function ApprovalPanel({ job, preview, canManage, onApproved }: { job: JobView; preview: JobPreview; canManage: boolean; onApproved?: (job: JobView) => void }) {
  const queryClient = useQueryClient();
  const destructive = preview.preview.destructive.length > 0;
  const [confirmed, setConfirmed] = useState(false);
  const [automation, setAutomation] = useState<AutomationPolicy>(() => startingPolicy(job.automation_policy, canManage ? ["suppress", "defer", "allow_selected", "allow_all"] : ["suppress", "defer", "allow_selected"]));
  const policy = policyBody(automation);
  const [problems, setProblems] = useState<string[]>([]);
  const [stale, setStale] = useState(false);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: migrationKeys.job(job.id) });
    void queryClient.invalidateQueries({ queryKey: migrationKeys.overview });
  };
  const approve = useMutation({
    mutationFn: () => migrationApi.approve(job.id, { preview_fingerprint: preview.fingerprint, confirm_destructive: destructive ? confirmed : undefined, automation_policy: policy ?? undefined }),
    onSuccess: (next) => {
      toast.success("Approved. The migration is starting.");
      setProblems([]);
      refresh();
      onApproved?.(next);
    },
    onError: (error) => {
      if (isApiError(error) && error.code === "preview_stale") {
        setStale(true);
        return;
      }
      const listed = isApiError(error) ? (error.details?.problems as unknown) : null;
      if (Array.isArray(listed)) {
        setProblems(listed.filter((p): p is string => typeof p === "string"));
        return;
      }
      toast.error(errorMessage(error));
    },
  });
  const again = useMutation({
    mutationFn: () => migrationApi.previewAgain(job.id),
    onSuccess: () => {
      setStale(false);
      toast.success("Making the preview again.");
      refresh();
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  if (destructive && !canManage) {
    return (
      <p className="text-sm" data-testid="approval-needs-manage">
        This preview replaces or removes something, and approving that needs the migration.manage permission. Change the plan so nothing is replaced (for playlists: merge, append or keep separate), then make the preview again.
      </p>
    );
  }
  return (
    <div className="grid gap-3" data-testid="approval-panel">
      {stale && (
        <div role="alert" className="grid gap-2 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm">
          <p>The preview changed or expired since you looked at it. Make it again and review it before approving.</p>
          <div>
            <Button variant="outline" onClick={() => again.mutate()} disabled={again.isPending}>
              <RefreshCw aria-hidden /> Make the preview again
            </Button>
          </div>
        </div>
      )}
      {problems.length > 0 && (
        <div role="alert" className="grid gap-1 rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-sm">
          <p className="font-medium">The migration can’t start yet:</p>
          <ul className="list-disc pl-5">
            {problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      )}
      <AutomationChoice value={automation} onChange={setAutomation} atApproval />
      {destructive && (
        <label className="flex items-start gap-2 text-sm">
          <Checkbox checked={confirmed} onCheckedChange={(v) => setConfirmed(v === true)} className="mt-0.5" />
          <span>I understand the operations listed above replace or remove something.</span>
        </label>
      )}
      <div>
        <Button onClick={() => approve.mutate()} disabled={approve.isPending || stale || policy === null || (destructive && !confirmed)}>
          <Check aria-hidden /> Approve and start
        </Button>
      </div>
    </div>
  );
}
