"use client";

/**
 * Sonara Vault (Phase 40), W1: protected operations (`/vault/operations`, vault.use: everyone's with vault.restore or
 * vault.manage, else your own): destructive changes Vault protected first, what each affected and how it ended; for a
 * blocked one, vault.manage may let it go ahead without protection (with a reason, audited); with vault.restore, a
 * rollback after its preview. `?id=` opens one; `?kind=` filters the list.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ShieldAlert, Undo2 } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage } from "@/lib/api/errors";
import { opsKeys, vaultApi, vaultKeys } from "@/lib/vault/api";
import { formatCount } from "@/lib/vault/format";
import { humanize, label, OPERATION_KIND_LABELS, OPERATION_STATUS_LABELS, operationTone, ORIGIN_LABELS, REQUIREMENT_LABELS } from "@/lib/vault/labels";
import { OPERATION_ORIGINS, OPERATION_STATUSES, type OperationFilters, type OperationOrigin, type OperationStatus, type RollbackPreview, type VaultOperation } from "@/lib/vault/types";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { Badge, Facts, Panel, QueryState, Section, useVaultPermission, VaultPage } from "./shared";

const ANY = "any";

/** What an operation's state means, in plain words (blocked and pending explained). */
export function operationExplanation(op: Pick<VaultOperation, "status" | "pending" | "requirement">): string {
  if (op.pending || op.status === "protecting")
    return "Pending: a background job is saving what the change affects first, and nothing has changed yet. The page that made the change sends it again by itself for a few minutes; if it was closed, make the change again once the job has finished.";
  switch (op.status) {
    case "blocked":
      return "Blocked: protection was required and couldn’t be made, so the change didn’t happen. Fix what stopped the protection (see the error), or someone who manages Vault lets it go ahead without protection; then make the change again within 30 minutes.";
    case "protected":
      return "Protected: what it changes was saved first; the change is going ahead.";
    case "overridden":
      return "Went ahead without its required protection, because someone who manages Vault allowed it. Rows were still captured where possible.";
    case "completed":
      return "Completed after its protection was made.";
    case "failed":
      return "The operation failed after it was protected; what was saved first is still there.";
    case "rolled_back":
      return "Rolled back: what it changed was put back.";
    case "running":
      return "Running now.";
    default:
      return "";
  }
}

const FILE_STATE_LABELS: Record<string, string> = {
  restorable: "will come back",
  present: "are already back",
  occupied: "come back under a numbered name (another file is in their place)",
  read_only: "are in read-only places and can’t be written",
  unknown: "can’t be placed (their library or location is gone)",
};

export function affectedText(affected: Record<string, unknown>): string {
  const parts: string[] = [];
  const entities = (affected.entities ?? {}) as Record<string, number>;
  for (const [type, n] of Object.entries(entities)) parts.push(`${formatCount(n)} ${humanize(type).toLowerCase()}`);
  const files = (affected.files ?? {}) as Record<string, number>;
  const fileCount = Object.values(files).reduce((a, b) => a + b, 0);
  if (fileCount > 0) parts.push(`${formatCount(fileCount)} files${typeof affected.bytes === "number" && affected.bytes > 0 ? ` (${formatBytes(affected.bytes)})` : ""}`);
  return parts.join(", ") || "Nothing recorded";
}

function OverrideDialog({ op, onOpenChange }: { op: VaultOperation; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const [reason, setReason] = useState("");
  const override = useMutation({
    mutationFn: () => vaultApi.override(op.id, reason.trim()),
    onSuccess: async () => {
      toast.success("Allowed for 30 minutes. Make the change again to go ahead.");
      await queryClient.invalidateQueries({ queryKey: ["vault", "operations"] });
      onOpenChange(false);
    },
    onError: (error) => toast.error(errorMessage(error, "That didn’t work.")),
  });
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Go ahead without protection?</DialogTitle>
          <DialogDescription>
            If the change is made again within 30 minutes, it goes ahead without the protection it needs: what it deletes or replaces may not be recoverable. Your name and reason are kept in the audit log.
          </DialogDescription>
        </DialogHeader>
        <FormField label="Reason" hint="Up to 500 characters.">
          {(c) => <Textarea {...c} value={reason} maxLength={500} rows={3} onChange={(e) => setReason(e.target.value)} />}
        </FormField>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={() => override.mutate()} disabled={!reason.trim() || override.isPending}>
            {override.isPending ? "Allowing…" : "Allow without protection"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function RollbackSummary({ preview }: { preview: RollbackPreview }) {
  const files = preview.files as { total?: number; states?: Record<string, number>; bytes?: number };
  const rows = Object.entries(preview.rows);
  return (
    <div className="grid gap-2 text-sm" data-testid="rollback-preview">
      {rows.length > 0 ? (
        <p>
          Rows put back: {rows.map(([table, n]) => `${formatCount(n)} in ${humanize(table).toLowerCase()}`).join(", ")}.
          {preview.row_conflicts > 0 ? ` ${formatCount(preview.row_conflicts)} exist again and are left as they are.` : ""}
        </p>
      ) : (
        <p>No rows to put back.</p>
      )}
      {(files.total ?? 0) > 0 && (
        <p>
          Files ({formatCount(files.total ?? 0)}, {formatBytes(files.bytes ?? 0)}):{" "}
          {Object.entries(files.states ?? {})
            .map(([state, n]) => `${formatCount(n)} ${FILE_STATE_LABELS[state] ?? humanize(state).toLowerCase()}`)
            .join("; ")}
          .
        </p>
      )}
      {preview.problems.map((p) => (
        <p key={p} className="text-destructive">
          {p}
        </p>
      ))}
      {preview.notes.map((n) => (
        <p key={n} className="text-muted-foreground">
          {n}
        </p>
      ))}
    </div>
  );
}

function RollbackDialog({ op, onOpenChange }: { op: VaultOperation; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const preview = useQuery({ queryKey: opsKeys.rollback(op.id), queryFn: () => vaultApi.rollbackPreview(op.id), staleTime: 0, gcTime: 0 });
  const rollback = useMutation({
    mutationFn: () => vaultApi.rollback(op.id),
    onSuccess: async (result) => {
      toast.success(result.job ? "Rollback started. The files come back in a background job; follow it in Active jobs." : "Rolled back.");
      await queryClient.invalidateQueries({ queryKey: ["vault", "operations"] });
      await queryClient.invalidateQueries({ queryKey: vaultKeys.jobs });
      onOpenChange(false);
    },
    onError: (error) => toast.error(errorMessage(error, "The rollback didn’t work.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !rollback.isPending && onOpenChange(o)}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Roll back “{op.summary || op.label}”?</DialogTitle>
          <DialogDescription>Puts back what this operation changed. Rows that exist again are kept as they are; a file now in a protected file’s place stays, and the protected copy comes back under a numbered name.</DialogDescription>
        </DialogHeader>
        {preview.isPending ? (
          <LoadingRegion label="Checking what can come back">
            <ListSkeleton rows={2} />
          </LoadingRegion>
        ) : preview.isError ? (
          <ErrorState error={preview.error} title="Couldn’t check the rollback" onRetry={() => void preview.refetch()} />
        ) : (
          <RollbackSummary preview={preview.data} />
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={rollback.isPending}>
            Cancel
          </Button>
          <Button onClick={() => rollback.mutate()} disabled={!preview.data?.possible || rollback.isPending} data-testid="rollback-confirm">
            <Undo2 aria-hidden /> {rollback.isPending ? "Rolling back…" : "Roll back"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function OperationDetail({ id }: { id: string }) {
  const manager = useVaultPermission("vault.manage");
  const restorer = useVaultPermission("vault.restore");
  const query = useQuery({ queryKey: opsKeys.operation(id), queryFn: () => vaultApi.operation(id) });
  const [dialog, setDialog] = useState<"override" | "rollback" | null>(null);
  return (
    <div className="grid gap-4">
      <Link href="/vault/operations" className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground underline-offset-4 hover:underline">
        <ArrowLeft className="size-4" aria-hidden /> Protected operations
      </Link>
      <QueryState query={query} label="Loading the operation" errorTitle="Couldn’t load this operation">
        {(op) => {
          const override = op.override as { reason?: string; at?: string; granted_until?: string } | null;
          const rollbackable = restorer && op.status !== "rolled_back" && op.status !== "blocked" && !op.pending;
          return (
            <Section id="operation" title={op.label} description={op.summary}>
              <Panel data-testid="vault-operation">
                <div className="flex flex-wrap gap-2">
                  <Badge tone={operationTone(op.status)}>{op.pending ? "Waiting for protection" : label(OPERATION_STATUS_LABELS, op.status)}</Badge>
                  <Badge tone="neutral">Protection: {label(REQUIREMENT_LABELS, op.requirement).toLowerCase()}</Badge>
                </div>
                <p className="text-sm">{operationExplanation(op)}</p>
                <Facts
                  items={[
                    ["Affected", affectedText(op.affected)],
                    ["Files protected", formatCount(op.protected_files)],
                    ["Started from", label(ORIGIN_LABELS, op.origin)],
                    ["When", formatDateTime(op.created_at)],
                    ["Finished", op.finished_at ? formatDateTime(op.finished_at) : "Not finished"],
                  ]}
                />
                {op.error && <p className="text-sm text-destructive">{op.error}</p>}
                {override?.reason && (
                  <p className="text-sm">
                    Allowed without protection{override.at ? ` on ${formatDateTime(override.at)}` : ""}: “{override.reason}”
                    {override.granted_until && op.status === "blocked" ? ` (until ${formatDateTime(override.granted_until)})` : ""}.
                  </p>
                )}
                <div className="flex flex-wrap gap-3 text-sm">
                  {op.point_id && restorer && (
                    <Link href={`/vault/points/${op.point_id}`} className="font-medium text-primary underline-offset-4 hover:underline">
                      The recovery point made first
                    </Link>
                  )}
                  {op.job_id && (
                    <Link href="/vault/jobs" className="font-medium text-primary underline-offset-4 hover:underline">
                      Its protection job
                    </Link>
                  )}
                </div>
                <div className="flex flex-wrap gap-2">
                  {manager && op.status === "blocked" && !override?.reason && (
                    <Button variant="outline" onClick={() => setDialog("override")}>
                      <ShieldAlert aria-hidden /> Allow without protection
                    </Button>
                  )}
                  {rollbackable && (
                    <Button variant="outline" onClick={() => setDialog("rollback")} data-testid="operation-rollback">
                      <Undo2 aria-hidden /> Roll back
                    </Button>
                  )}
                </div>
              </Panel>
              {dialog === "override" && <OverrideDialog op={op} onOpenChange={(o) => !o && setDialog(null)} />}
              {dialog === "rollback" && <RollbackDialog op={op} onOpenChange={(o) => !o && setDialog(null)} />}
            </Section>
          );
        }}
      </QueryState>
    </div>
  );
}

function OperationList({ initialKind }: { initialKind: string | null }) {
  const [filters, setFilters] = useState<Omit<OperationFilters, "cursor">>(initialKind ? { kind: initialKind } : {});
  const query = useInfiniteQuery({
    queryKey: opsKeys.operations(filters),
    queryFn: ({ pageParam }) => vaultApi.operations({ ...filters, limit: 25, cursor: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  return (
    <div className="grid gap-3">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3" role="group" aria-label="Filter operations">
        <FormField label="Operation">
          {(c) => (
            <SelectField
              {...c}
              value={filters.kind ?? ANY}
              onValueChange={(v) => setFilters((f) => ({ ...f, kind: v === ANY ? undefined : v }))}
              options={[{ value: ANY, label: "Any operation" }, ...Object.entries(OPERATION_KIND_LABELS).map(([value, text]) => ({ value, label: text }))]}
            />
          )}
        </FormField>
        <FormField label="Status">
          {(c) => (
            <SelectField
              {...c}
              value={filters.status ?? ANY}
              onValueChange={(v) => setFilters((f) => ({ ...f, status: v === ANY ? undefined : (v as OperationStatus) }))}
              options={[{ value: ANY, label: "Any status" }, ...OPERATION_STATUSES.map((s) => ({ value: s, label: label(OPERATION_STATUS_LABELS, s) }))]}
            />
          )}
        </FormField>
        <FormField label="Started from">
          {(c) => (
            <SelectField
              {...c}
              value={filters.origin ?? ANY}
              onValueChange={(v) => setFilters((f) => ({ ...f, origin: v === ANY ? undefined : (v as OperationOrigin) }))}
              options={[{ value: ANY, label: "Anywhere" }, ...OPERATION_ORIGINS.map((o) => ({ value: o, label: label(ORIGIN_LABELS, o) }))]}
            />
          )}
        </FormField>
      </div>
      <QueryState query={query} label="Loading protected operations" errorTitle="Couldn’t load protected operations">
        {(data) => {
          const ops = data.pages.flatMap((p) => p.items);
          if (ops.length === 0) return <EmptyState icon={ShieldAlert} title="No protected operations" description="Deleting, merging, replacing or moving library data is recorded here, with what was saved first." />;
          return (
            <div className="grid gap-3">
              <ul className="grid gap-2">
                {ops.map((op) => (
                  <li key={op.id} className="grid gap-1 rounded-lg border p-3 text-sm" data-testid="vault-operation-row">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link href={`/vault/operations?id=${op.id}`} className="font-medium underline-offset-4 hover:underline">
                        {op.label}
                      </Link>
                      <Badge tone={operationTone(op.status)}>{op.pending ? "Waiting for protection" : label(OPERATION_STATUS_LABELS, op.status)}</Badge>
                    </div>
                    <p className="text-muted-foreground">
                      {op.summary ? `${op.summary} · ` : ""}
                      {formatDateTime(op.created_at)}
                    </p>
                  </li>
                ))}
              </ul>
              {query.hasNextPage && (
                <Button variant="outline" className="justify-self-start" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
                  {query.isFetchingNextPage ? "Loading…" : "Show more"}
                </Button>
              )}
            </div>
          );
        }}
      </QueryState>
    </div>
  );
}

function OperationsBody() {
  const params = useSearchParams();
  const id = params.get("id");
  const restorer = useVaultPermission("vault.restore");
  const manager = useVaultPermission("vault.manage");
  if (id) return <OperationDetail id={id} />;
  return (
    <Section
      id="operations"
      title="Protected operations"
      description={`Changes that delete, merge, replace or move data are protected first: Vault saves what they change. ${restorer || manager ? "Everyone’s operations are listed." : "Your operations are listed."}`}
    >
      <Panel className="text-sm">
        <p>
          <span className="font-medium">Pending</span> means a background job is saving what the change affects first; the change waits and nothing has changed yet.{" "}
          <span className="font-medium">Blocked</span> means the required protection couldn’t be made, so the change didn’t happen.
        </p>
      </Panel>
      <OperationList initialKind={params.get("kind")} />
    </Section>
  );
}

export function OperationsPage() {
  return (
    <VaultPage permission="vault.use">
      <OperationsBody />
    </VaultPage>
  );
}
