"use client";

/**
 * Sonara Vault (Phase 40), W1: "Back up now": run a policy (or a one-off copy of the database and configuration on
 * this server) after a preview of what it would store and move. Every number in the preview is the server's estimate
 * (`POST /vault/backups/preview`) and is labelled so.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, DatabaseBackup } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage } from "@/lib/api/errors";
import { vaultApi, vaultKeys } from "@/lib/vault/api";
import { formatCount, formatMoney, formatSeconds } from "@/lib/vault/format";
import { CATEGORY_LABELS, label, POINT_KIND_LABELS } from "@/lib/vault/labels";
import type { BackupPreview, VaultPolicy } from "@/lib/vault/types";
import { formatBytes } from "@/lib/utils/format";
import { EstimateLabel } from "./shared";

const ONE_OFF = "one-off";

export const PREVIEW_WARNINGS: Record<string, string> = {
  one_place: "Every copy would be on this server. Losing this server or its disk would lose them all; add a destination somewhere else.",
  same_disk: "This server’s backup folder is on the same disk as the data it backs up.",
  no_encryption: "This destination isn’t encrypted.",
  quota: "This backup may not fit in the destination’s quota.",
  budget: "This backup may go over a budget set on the policy.",
  roots_excluded: "Some library folders aren’t included.",
};

export function PreviewSummary({ preview }: { preview: BackupPreview }) {
  return (
    <div className="grid gap-3 text-sm" data-testid="backup-preview">
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-medium">{label(POINT_KIND_LABELS, preview.planned_kind)}</p>
        <EstimateLabel>Estimates</EstimateLabel>
      </div>
      {preview.full_reason && <p className="text-muted-foreground">A full backup is planned: {preview.full_reason}</p>}
      <p className="text-muted-foreground">
        {preview.categories.map((c) => label(CATEGORY_LABELS, c)).join(", ") || "Nothing selected"} · {formatBytes(preview.bytes)} in all
        {preview.assets > 0 ? ` · ${formatCount(preview.assets)} files` : ""}
      </p>
      {preview.excluded_roots.length > 0 && <p className="text-muted-foreground">Left out: {preview.excluded_roots.map((r) => r.name).join(", ")}.</p>}
      <ul className="grid gap-2">
        {preview.destinations.map((d) => (
          <li key={d.id} className="grid gap-1 rounded-lg border p-3">
            <p className="font-medium">{d.name}</p>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-muted-foreground">
              <dt>New data to store</dt>
              <dd className="text-foreground tabular-nums">{formatBytes(d.new_bytes)}</dd>
              <dt>Already stored, reused</dt>
              <dd className="text-foreground tabular-nums">{formatBytes(d.reused_bytes)}</dd>
              <dt>To transfer</dt>
              <dd className="text-foreground tabular-nums">{formatBytes(d.transfer_bytes)}</dd>
              {d.to_hash_assets > 0 && (
                <>
                  <dt>Files not yet checked</dt>
                  <dd className="text-foreground tabular-nums">
                    {formatCount(d.to_hash_assets)} ({formatBytes(d.to_hash_bytes)}, counted as new)
                  </dd>
                </>
              )}
              <dt>Time</dt>
              <dd className="text-foreground">{d.estimated_duration_s === null ? "Not estimated" : `About ${formatSeconds(d.estimated_duration_s)}`}</dd>
              <dt>Monthly storage cost</dt>
              <dd className="text-foreground">{d.estimated_monthly_cost ? `About ${formatMoney(d.estimated_monthly_cost.amount, d.estimated_monthly_cost.currency)}` : "No price set"}</dd>
            </dl>
            {d.estimated_monthly_cost?.notice && <p className="text-xs text-muted-foreground">{d.estimated_monthly_cost.notice}</p>}
          </li>
        ))}
      </ul>
      {preview.warnings.length > 0 && (
        <ul className="grid gap-1" aria-label="Warnings">
          {preview.warnings.map((w, i) => {
            const where = w.destination_id ? preview.destinations.find((d) => d.id === w.destination_id)?.name : null;
            return (
              <li key={`${w.code}-${w.destination_id ?? i}`} className="flex gap-2 text-sm">
                <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
                <span>
                  {where ? `${where}: ` : ""}
                  {PREVIEW_WARNINGS[w.code] ?? w.code}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function BackUpNowDialog({ open, onOpenChange, policies, policyId }: { open: boolean; onOpenChange: (open: boolean) => void; policies: VaultPolicy[]; policyId?: string }) {
  const queryClient = useQueryClient();
  const [choice, setChoice] = useState<string>(policyId ?? policies.find((p) => p.enabled)?.id ?? ONE_OFF);
  const [note, setNote] = useState("");
  const body = choice === ONE_OFF ? {} : { policy_id: choice };
  const preview = useQuery({
    queryKey: [...vaultKeys.points, "preview", choice],
    queryFn: () => vaultApi.previewBackup(body),
    enabled: open,
    staleTime: 0,
    gcTime: 0,
  });
  const start = useMutation({
    mutationFn: () => vaultApi.backUp({ ...body, ...(note.trim() ? { note: note.trim() } : {}) }),
    onSuccess: async () => {
      toast.success("Backup started. Follow it in Active jobs.");
      onOpenChange(false);
      setNote("");
      await queryClient.invalidateQueries({ queryKey: vaultKeys.jobs });
      await queryClient.invalidateQueries({ queryKey: vaultKeys.overview });
    },
    onError: (error) => toast.error(errorMessage(error, "The backup couldn’t start.")),
  });
  const options = [
    ...policies.map((p) => ({ value: p.id, label: p.enabled ? `Policy: ${p.name}` : `Policy: ${p.name} (turned off)` })),
    { value: ONE_OFF, label: "Database and configuration, on this server only" },
  ];
  return (
    <Dialog open={open} onOpenChange={(next) => !start.isPending && onOpenChange(next)}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Back up now</DialogTitle>
          <DialogDescription>Check what the backup would store and move, then start it. It runs in the background; you can leave this page.</DialogDescription>
        </DialogHeader>
        <FormField label="What to back up" hint={choice === ONE_OFF ? "A one-off point is kept as long as operation points (Vault settings); pin it to keep it." : undefined}>{(control) => <SelectField {...control} value={choice} onValueChange={setChoice} options={options} />}</FormField>
        {preview.isPending ? (
          <LoadingRegion label="Estimating the backup">
            <ListSkeleton rows={2} />
          </LoadingRegion>
        ) : preview.isError ? (
          <ErrorState error={preview.error} title="Couldn’t estimate this backup" onRetry={() => void preview.refetch()} />
        ) : (
          <PreviewSummary preview={preview.data} />
        )}
        <FormField label="Note" optional hint="Kept with the recovery point, for example why you made it.">
          {(control) => <Textarea {...control} value={note} maxLength={2000} rows={2} onChange={(e) => setNote(e.target.value)} />}
        </FormField>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={start.isPending}>
            Cancel
          </Button>
          <Button onClick={() => start.mutate()} disabled={start.isPending} data-testid="backup-start">
            <DatabaseBackup aria-hidden /> {start.isPending ? "Starting…" : "Start backup"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
