"use client";

/**
 * Sonara Vault (Phase 40), W1: one recovery point (`/vault/points/[id]`, vault.restore): what it covers per kind of
 * data, its chain, and for vault.manage its copies per destination, verification runs, why retention keeps it, the
 * note, pin and unpin, and verify now. "Browse" opens the Explorer only once that page is built; the database archive
 * download (system.manage) is offered only where the server can send one (earlier backups, unencrypted copies).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, BadgeCheck, Download, FolderSearch, Pin, PinOff, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { adminApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { opsKeys, vaultApi, vaultKeys } from "@/lib/vault/api";
import { formatCount } from "@/lib/vault/format";
import {
  CATEGORY_LABELS,
  COPY_STATE_LABELS,
  copyTone,
  COVERAGE_REASON_LABELS,
  COVERAGE_STATE_LABELS,
  coverageTone,
  label,
  POINT_KIND_LABELS,
  POINT_STATUS_LABELS,
  pointStatusTone,
  VERIFICATION_LABELS,
  VERIFICATION_RESULT_LABELS,
  verificationTone,
  VERIFY_LEVEL_LABELS,
} from "@/lib/vault/labels";
import { vaultPageBuilt } from "@/lib/vault/nav";
import { isConflict } from "@/lib/vault/protected-action";
import { CATEGORIES, VERIFY_LEVELS, type CategoryCoverage, type RecoveryPoint, type VerifyLevel } from "@/lib/vault/types";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { Badge, Facts, Panel, QueryState, Section, useVaultPermission, VaultPage } from "./shared";

/** Whether `/admin/backups/{id}/download` can send this point's database archive (an earlier backup's file, or an unencrypted stored copy). */
export function canDownloadArchive(point: RecoveryPoint): boolean {
  if (point.legacy) return true;
  if (!["complete", "partial"].includes(point.status) || !point.categories.includes("database")) return false;
  return (point.copies ?? []).some((c) => !c.encrypted && (c.state === "stored" || c.state === "verified"));
}

/** A category's state and why it isn't complete, in words. */
export function coverageText(entry: CategoryCoverage): string {
  const parts: string[] = [];
  if (entry.reasons?.length) parts.push(entry.reasons.map((r) => COVERAGE_REASON_LABELS[r] ?? r).join("; "));
  if (entry.reason) parts.push(COVERAGE_REASON_LABELS[entry.reason] ?? entry.reason);
  if (entry.note) parts.push(entry.note);
  const counts: string[] = [];
  if (typeof entry.assets === "number") counts.push(`${formatCount(entry.assets)} files`);
  if (typeof entry.bytes === "number") counts.push(formatBytes(entry.bytes));
  if (typeof entry.rows === "number") counts.push(`${formatCount(entry.rows)} rows`);
  if (entry.missing) counts.push(`${formatCount(entry.missing)} missing`);
  if (entry.changed) counts.push(`${formatCount(entry.changed)} changed while read`);
  if (entry.skipped) counts.push(`${formatCount(entry.skipped)} skipped`);
  return [counts.join(", "), ...parts].filter(Boolean).join(". ");
}

function Coverage({ point }: { point: RecoveryPoint }) {
  const categories = point.coverage.categories ?? {};
  const keys = [...CATEGORIES.filter((c) => c in categories), ...Object.keys(categories).filter((c) => !(CATEGORIES as readonly string[]).includes(c))];
  return (
    <div className="grid gap-3">
      {keys.length === 0 ? (
        <p className="text-sm text-muted-foreground">This point doesn’t say what it covers{point.legacy ? " (it’s an earlier database backup)" : ""}.</p>
      ) : (
        <ul className="grid gap-2" data-testid="point-coverage">
          {keys.map((key) => {
            const entry = categories[key]!;
            const text = coverageText(entry);
            return (
              <li key={key} className="grid gap-0.5 rounded-lg border px-3 py-2 text-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-medium">{label(CATEGORY_LABELS, key)}</span>
                  <Badge tone={coverageTone(entry.state)}>{label(COVERAGE_STATE_LABELS, entry.state)}</Badge>
                </div>
                {text && <p className="text-muted-foreground">{text}</p>}
              </li>
            );
          })}
        </ul>
      )}
      {point.coverage.excluded_roots && point.coverage.excluded_roots.length > 0 && (
        <p className="text-sm text-muted-foreground">Library folders left out: {point.coverage.excluded_roots.map((r) => r.name).join(", ")}.</p>
      )}
      {point.coverage.regenerable && Object.keys(point.coverage.regenerable).length > 0 && (
        <p className="text-sm text-muted-foreground">
          Never backed up because Sonara makes them again: {Object.values(point.coverage.regenerable).join(", ").toLowerCase()}.
        </p>
      )}
    </div>
  );
}

function Copies({ point }: { point: RecoveryPoint }) {
  const copies = point.copies ?? [];
  if (copies.length === 0) return <p className="text-sm text-muted-foreground">No copies are recorded for this point.</p>;
  return (
    <ul className="grid gap-2" data-testid="point-copies">
      {copies.map((c) => (
        <li key={c.destination_id} className="grid gap-1 rounded-lg border px-3 py-2 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-medium">{c.destination_name}</span>
            <span className="flex flex-wrap gap-1.5">
              <Badge tone={copyTone(c.state)}>{label(COPY_STATE_LABELS, c.state)}</Badge>
              <Badge tone={c.encrypted ? "good" : "neutral"}>{c.encrypted ? "Encrypted" : "Not encrypted"}</Badge>
            </span>
          </div>
          <p className="text-muted-foreground">
            {formatBytes(c.bytes_new)} new, {formatCount(c.objects_new)} new objects
            {c.verify_level ? ` · checked: ${label(VERIFY_LEVEL_LABELS, c.verify_level).toLowerCase()} on ${formatDateTime(c.verified_at)}` : " · not verified yet"}
            {c.retain_until ? ` · the provider keeps it until ${formatDateTime(c.retain_until)}` : ""}
          </p>
          {c.error && <p className="text-destructive">{c.error}</p>}
        </li>
      ))}
    </ul>
  );
}

function Verifications({ pointId }: { pointId: string }) {
  const query = useQuery({ queryKey: opsKeys.verifications(pointId), queryFn: () => vaultApi.verifications(pointId) });
  return (
    <QueryState query={query} label="Loading verifications" errorTitle="Couldn’t load the verification runs" rows={1}>
      {(data) =>
        data.items.length === 0 ? (
          <p className="text-sm text-muted-foreground">This point hasn’t been verified yet.</p>
        ) : (
          <ul className="grid gap-2">
            {data.items.map((v) => (
              <li key={v.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm">
                <span>
                  {label(VERIFY_LEVEL_LABELS, v.level)} · {formatDateTime(v.finished_at ?? v.started_at)}
                  <span className="text-muted-foreground">
                    {" "}
                    · {formatCount(v.checked)} checked{v.failed ? `, ${formatCount(v.failed)} failed` : ""}
                  </span>
                </span>
                <Badge tone={v.status === "passed" ? "good" : v.status === "running" ? "neutral" : "bad"}>{label(VERIFICATION_RESULT_LABELS, v.status)}</Badge>
              </li>
            ))}
          </ul>
        )
      }
    </QueryState>
  );
}

const BLOCKER_LABELS: Record<string, string> = { provider_lock: "the destination’s provider keeps it locked for now" };

function KeepReasons({ point }: { point: RecoveryPoint }) {
  const query = useQuery({ queryKey: opsKeys.retention(point.policy_id), queryFn: () => vaultApi.retentionPreview(point.policy_id) });
  return (
    <QueryState query={query} label="Loading retention" errorTitle="Couldn’t check retention for this point" rows={1}>
      {(data) => {
        const entry = data.points.find((p) => p.point_id === point.id);
        if (!entry) return <p className="text-sm text-muted-foreground">Retention doesn’t consider this point (it has been removed or isn’t finished).</p>;
        if (entry.keep)
          return (
            <div className="grid gap-1 text-sm" data-testid="point-keep-reasons">
              <p>Retention keeps this point:</p>
              <ul className="list-disc pl-5 text-muted-foreground">
                {entry.labels.map((l, i) => (
                  <li key={`${l}-${i}`}>{l}</li>
                ))}
              </ul>
            </div>
          );
        return (
          <p className="text-sm" data-testid="point-keep-reasons">
            {entry.blockers.length > 0
              ? `Retention would remove this point, but ${entry.blockers.map((b) => BLOCKER_LABELS[b] ?? b).join("; ")}.`
              : "No retention rule keeps this point: it will be removed the next time retention runs. Pin it to keep it."}
          </p>
        );
      }}
    </QueryState>
  );
}

function NoteDialog({ point, open, onOpenChange }: { point: RecoveryPoint; open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const [note, setNote] = useState(point.note ?? "");
  const save = useMutation({
    mutationFn: () => vaultApi.setNote(point.id, note.trim()),
    onSuccess: async () => {
      toast.success("Note saved.");
      onOpenChange(false);
      await queryClient.invalidateQueries({ queryKey: vaultKeys.points });
    },
    onError: (error) => toast.error(errorMessage(error, "The note couldn’t be saved.")),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Note</DialogTitle>
          <DialogDescription>Kept with the recovery point. Leave it empty to remove the note.</DialogDescription>
        </DialogHeader>
        <FormField label="Note">{(c) => <Textarea {...c} value={note} maxLength={2000} rows={4} onChange={(e) => setNote(e.target.value)} />}</FormField>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending}>
            {save.isPending ? "Saving…" : "Save note"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function VerifyDialog({ point, open, onOpenChange }: { point: RecoveryPoint; open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const [level, setLevel] = useState<VerifyLevel>("checksum");
  const [destination, setDestination] = useState("all");
  const verify = useMutation({
    mutationFn: () => vaultApi.verify(point.id, level, destination === "all" ? null : destination),
    onSuccess: async () => {
      toast.success("Verification started. Follow it in Active jobs.");
      onOpenChange(false);
      await queryClient.invalidateQueries({ queryKey: vaultKeys.jobs });
    },
    onError: (error) => toast.error(errorMessage(error, "The verification couldn’t start.")),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Verify this point</DialogTitle>
          <DialogDescription>Reads the copies back and checks them. Each level includes the ones before it; higher levels read more data.</DialogDescription>
        </DialogHeader>
        <FormField label="How thoroughly">
          {(c) => <SelectField {...c} value={level} onValueChange={(v) => setLevel(v as VerifyLevel)} options={VERIFY_LEVELS.map((l) => ({ value: l, label: label(VERIFY_LEVEL_LABELS, l) }))} />}
        </FormField>
        {(point.copies?.length ?? 0) > 1 && (
          <FormField label="Copies">
            {(c) => (
              <SelectField
                {...c}
                value={destination}
                onValueChange={setDestination}
                options={[{ value: "all", label: "Every destination" }, ...(point.copies ?? []).map((copy) => ({ value: copy.destination_id, label: copy.destination_name }))]}
              />
            )}
          </FormField>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={() => verify.mutate()} disabled={verify.isPending} data-testid="point-verify-start">
            {verify.isPending ? "Starting…" : "Start verification"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Actions({ point }: { point: RecoveryPoint }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const manager = useVaultPermission("vault.manage");
  const admin = useVaultPermission("system.manage");
  const [dialog, setDialog] = useState<"note" | "verify" | "delete" | null>(null);
  const pin = useMutation({
    mutationFn: () => (point.pinned ? vaultApi.unpin(point.id) : vaultApi.pin(point.id)),
    onSuccess: async (next) => {
      toast.success(next.pinned ? "Pinned: retention keeps this point until you unpin it." : "Unpinned: retention rules decide again.");
      await queryClient.invalidateQueries({ queryKey: vaultKeys.points });
    },
    onError: (error) => toast.error(errorMessage(error, "That didn’t work.")),
  });
  const browse = vaultPageBuilt("explorer");
  const live = point.status === "complete" || point.status === "partial";
  return (
    <div className="flex flex-wrap gap-2">
      {browse && live && (
        <Button variant="outline" asChild>
          <Link href={`/vault/explorer?point=${encodeURIComponent(point.id)}`}>
            <FolderSearch aria-hidden /> Browse
          </Link>
        </Button>
      )}
      {manager && live && (
        <Button variant="outline" onClick={() => pin.mutate()} disabled={pin.isPending} data-testid="point-pin">
          {point.pinned ? <PinOff aria-hidden /> : <Pin aria-hidden />} {point.pinned ? "Unpin" : "Pin"}
        </Button>
      )}
      {manager && live && (
        <Button variant="outline" onClick={() => setDialog("verify")} data-testid="point-verify">
          <BadgeCheck aria-hidden /> Verify now
        </Button>
      )}
      {manager && (
        <Button variant="outline" onClick={() => setDialog("note")}>
          {point.note ? "Edit note" : "Add note"}
        </Button>
      )}
      {admin && canDownloadArchive(point) && (
        <Button variant="outline" asChild>
          <a href={adminApi.backupDownloadUrl(point.id)} download data-testid="backup-download">
            <Download aria-hidden /> Download database archive
          </a>
        </Button>
      )}
      {admin && point.legacy && (
        <Button variant="destructive" onClick={() => setDialog("delete")} data-testid="point-delete">
          <Trash2 aria-hidden /> Delete
        </Button>
      )}
      {dialog === "note" && <NoteDialog point={point} open onOpenChange={(o) => !o && setDialog(null)} />}
      {dialog === "verify" && <VerifyDialog point={point} open onOpenChange={(o) => !o && setDialog(null)} />}
      <ConfirmDialog
        open={dialog === "delete"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Delete this earlier backup?"
        description="The backup file from before Sonara Vault is deleted for good. Recovery points made by Vault are removed by retention instead."
        confirmLabel="Delete backup"
        destructive
        onConfirm={async () => {
          try {
            await vaultApi.deleteLegacy(point.id);
          } catch (error) {
            toast.error(isConflict(error, "vault_point") ? "This is a Vault recovery point: retention removes it, not a delete." : errorMessage(error, "The backup couldn’t be deleted."));
            throw error;
          }
          toast.success("Backup deleted.");
          await queryClient.invalidateQueries({ queryKey: vaultKeys.points });
          router.push("/vault/points");
        }}
      />
    </div>
  );
}

function PointBody({ id }: { id: string }) {
  const manager = useVaultPermission("vault.manage");
  const query = useQuery({ queryKey: opsKeys.point(id), queryFn: () => vaultApi.point(id) });
  return (
    <div className="grid gap-6">
      <Link href="/vault/points" className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground underline-offset-4 hover:underline">
        <ArrowLeft className="size-4" aria-hidden /> Recovery points
      </Link>
      <QueryState query={query} label="Loading the recovery point" errorTitle="Couldn’t load this recovery point" rows={4}>
        {(point) => (
          <div className="grid gap-8" data-testid="vault-point-detail">
            <div className="grid gap-3">
              <h2 className="text-lg font-semibold tracking-tight">
                {label(POINT_KIND_LABELS, point.kind)}, {formatDateTime(point.completed_at ?? point.created_at)}
              </h2>
              <div className="flex flex-wrap gap-2">
                <Badge tone={pointStatusTone(point.status)}>{label(POINT_STATUS_LABELS, point.status)}</Badge>
                <Badge tone={verificationTone(point.verification)}>{label(VERIFICATION_LABELS, point.verification)}</Badge>
                {point.pinned && <Badge tone="neutral">Pinned</Badge>}
                {!point.instance_complete && point.status !== "failed" && <Badge tone="neutral">Not a whole-server backup</Badge>}
              </div>
              {point.error && <p className="text-sm text-destructive">{point.error}</p>}
              <Actions point={point} />
            </div>
            <Panel>
              <Facts
                items={[
                  ["Policy", point.policy_name ?? (point.legacy ? "Earlier database backup" : "None (one-off)")],
                  ["Started", formatDateTime(point.created_at)],
                  ["Finished", point.completed_at ? formatDateTime(point.completed_at) : "Not finished"],
                  ["Size", typeof point.counts.bytes_total === "number" ? formatBytes(point.counts.bytes_total) : "Not recorded"],
                  ["New data stored", typeof point.counts.bytes_new === "number" ? formatBytes(point.counts.bytes_new) : "Not recorded"],
                  ["Last verified", point.verified_at ? formatDateTime(point.verified_at) : "Never"],
                  ["Last restore test", point.restore_tested_at ? formatDateTime(point.restore_tested_at) : "Never"],
                  ["Expires", point.expires_at ? formatDateTime(point.expires_at) : "When retention removes it"],
                  ...(point.protected_until ? ([["Protected until", formatDateTime(point.protected_until)]] as [string, string][]) : []),
                  ...(point.boundary.sonara_version ? ([["Made by Sonara", point.boundary.sonara_version]] as [string, string][]) : []),
                  ...(point.operation_id
                    ? ([
                        [
                          "Made before",
                          <Link key="op" href={`/vault/operations?id=${encodeURIComponent(point.operation_id)}`} className="underline-offset-4 hover:underline">
                            a protected operation
                          </Link>,
                        ],
                      ] as [string, ReactNode][])
                    : []),
                ]}
              />
              {point.note && <p className="text-sm">Note: {point.note}</p>}
            </Panel>
            <Section id="coverage" title="What it covers">
              <Coverage point={point} />
            </Section>
            {(point.parent_id || point.base_id) && (
              <Section id="chain" title="Backup chain" description="This point only holds what changed; restoring it also reads the points it builds on.">
                <ul className="grid gap-1 text-sm">
                  {point.base_id && (
                    <li>
                      Full backup it builds on:{" "}
                      <Link href={`/vault/points/${point.base_id}`} className="underline-offset-4 hover:underline">
                        open
                      </Link>
                    </li>
                  )}
                  {point.parent_id && point.parent_id !== point.base_id && (
                    <li>
                      Previous point in the chain:{" "}
                      <Link href={`/vault/points/${point.parent_id}`} className="underline-offset-4 hover:underline">
                        open
                      </Link>
                    </li>
                  )}
                </ul>
              </Section>
            )}
            {manager && point.copies && (
              <Section id="copies" title="Copies">
                <Copies point={point} />
              </Section>
            )}
            {manager && (
              <Section id="verification" title="Verification runs">
                <Verifications pointId={point.id} />
              </Section>
            )}
            {manager && (point.status === "complete" || point.status === "partial") && (
              <Section id="retention" title="Why it’s kept">
                <KeepReasons point={point} />
              </Section>
            )}
          </div>
        )}
      </QueryState>
    </div>
  );
}

export function RecoveryPointPage({ id }: { id: string | undefined }) {
  return <VaultPage permission="vault.restore">{id ? <PointBody id={id} /> : <EmptyState title="Recovery point not found" />}</VaultPage>;
}
