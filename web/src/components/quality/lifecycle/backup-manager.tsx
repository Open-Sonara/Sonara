"use client";

/**
 * Sonara Quality (Phase 36), QL: the Backup Manager (`/quality/backups`, §52.22): backups of files that upgrades
 * replaced, their checks and retention, the space they use, and the actions Check now, Restore, Delete and Clean up.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, HardDrive } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { qualityKeys } from "@/lib/quality/api";
import {
  BACKUP_REASON_LABELS,
  BACKUP_STATE_LABELS,
  BACKUP_STATES,
  backupDeletion,
  backupRestorable,
  backupTone,
  formatOf,
  lifecycleApi,
  lifecycleKeys,
  retentionText,
  summaryCounts,
  type BackupState,
  type BackupSummary,
  type QualityBackup,
} from "@/lib/quality/lifecycle";
import { formatBytes, formatDate, formatRelativeTime } from "@/lib/utils/format";
import { BackupCleanupDialog } from "./cleanup-dialog";
import { RollbackDialog } from "./rollback-dialog";

type StateFilter = "all" | BackupState;
const PAGE = 50;

function SummaryPanel({ summary }: { summary: BackupSummary }) {
  const user = useCurrentUser();
  const counts = summaryCounts(summary);
  return (
    <div className="grid gap-3" data-testid="backup-summary">
      {!summary.configured && (
        <div className="flex items-start gap-3 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" role="status">
          <HardDrive className="mt-0.5 size-4 shrink-0" aria-hidden />
          <div className="grid gap-1">
            <p className="font-medium">No backup location is configured</p>
            <p className="text-pretty">
              Upgrades that replace a file wait until there is one (or keep both files). Add a rule for “Audio backups” in{" "}
              {hasPermission(user, "storage.manage") ? (
                <Link href="/settings/storage/rules" className="underline underline-offset-4">
                  Storage → Rules
                </Link>
              ) : (
                "Storage → Rules (an administrator can)"
              )}
              .
            </p>
          </div>
        </div>
      )}
      <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-3">
        <div className="grid gap-0.5">
          <dt className="text-muted-foreground">Backups</dt>
          <dd className="font-medium">{counts.length ? counts.map((c) => `${c.count.toLocaleString("en-US")} ${BACKUP_STATE_LABELS[c.state].toLowerCase()}`).join(" · ") : "None yet"}</dd>
        </div>
        <div className="grid gap-0.5">
          <dt className="text-muted-foreground">Space used</dt>
          <dd className="font-medium">
            {formatBytes(summary.used_bytes)}
            {summary.quota_bytes ? ` of ${formatBytes(summary.quota_bytes)}` : ""}
          </dd>
        </div>
        <div className="grid gap-0.5">
          <dt className="text-muted-foreground">Maintenance</dt>
          <dd className="font-medium">
            {summary.maintenance_enabled ? "Scheduled checks and expiry on" : "Scheduled checks and expiry off"}
            {" · "}
            {summary.automatic_cleanup ? "automatic cleanup on" : "automatic cleanup off"}
          </dd>
        </div>
      </dl>
    </div>
  );
}

function BackupRow({ backup, onVerify, onRestore, onDelete, verifying }: { backup: QualityBackup; onVerify: () => void; onRestore: () => void; onDelete: () => void; verifying: boolean }) {
  const user = useCurrentUser();
  const manage = hasPermission(user, "quality.manage");
  const deletion = backupDeletion(backup, user);
  const checked = backup.verified_at ? `${backup.verify_ok === false ? "Failed its check" : "Checked"} ${formatRelativeTime(backup.verified_at)}` : "Not checked yet";
  return (
    <li className="grid gap-2 rounded-xl border p-3" data-testid="backup-row" data-backup-id={backup.id}>
      <div className="flex flex-wrap items-center gap-2">
        {backup.track_id ? (
          <Link href={`/tracks/${backup.track_id}`} className="font-medium underline-offset-4 hover:underline">
            {backup.track_title ?? "Untitled recording"}
          </Link>
        ) : (
          <span className="font-medium">{backup.track_title ?? "A removed recording"}</span>
        )}
        <ToneBadge tone={backupTone(backup.state)}>{BACKUP_STATE_LABELS[backup.state]}</ToneBadge>
        {backup.protected && <ToneBadge tone="neutral">Protected</ToneBadge>}
      </div>
      <p className="text-sm text-muted-foreground">
        {[formatOf(backup.original_quality), backup.size_bytes ? formatBytes(backup.size_bytes) : null, BACKUP_REASON_LABELS[backup.reason], `Made ${formatDate(backup.created_at)}`]
          .filter(Boolean)
          .join(" · ")}
      </p>
      <p className="text-sm text-muted-foreground">
        {[backup.location_name ? `On ${backup.location_name}` : "Its location was removed", retentionText(backup, new Date(), formatDate), checked].join(" · ")}
      </p>
      {backup.same_device && backup.state !== "deleted" && <p className="text-sm text-muted-foreground">It’s on the same disk as the library: handy for a restore, no protection if that disk fails.</p>}
      {!backup.reachable && backup.state !== "deleted" && (
        <p className="text-sm text-destructive" role="status">
          Its storage location can’t be reached right now.
        </p>
      )}
      {manage && backup.state !== "deleted" && (
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" onClick={onVerify} disabled={verifying || backup.state === "creating" || backup.state === "restoring"}>
            {verifying ? "Checking…" : "Check now"}
          </Button>
          {backupRestorable(backup) && (
            <Button variant="outline" size="sm" onClick={onRestore}>
              Restore
            </Button>
          )}
          <Button variant="destructive" size="sm" onClick={onDelete} disabled={!deletion.allowed} aria-describedby={deletion.reason ? `backup-delete-${backup.id}` : undefined}>
            Delete
          </Button>
          {deletion.reason && (
            <span id={`backup-delete-${backup.id}`} className="text-xs text-muted-foreground">
              {deletion.reason}
            </span>
          )}
        </div>
      )}
    </li>
  );
}

export function BackupManager() {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const manage = hasPermission(user, "quality.manage");
  const [state, setState] = useState<StateFilter>("all");
  const [restore, setRestore] = useState<QualityBackup | null>(null);
  const [remove, setRemove] = useState<QualityBackup | null>(null);
  const [cleanup, setCleanup] = useState(false);
  const [verifying, setVerifying] = useState<string | null>(null);
  const params = { ...(state === "all" ? {} : { state }), limit: PAGE };
  const summary = useQuery({ queryKey: lifecycleKeys.backupSummary, queryFn: lifecycleApi.backupSummary });
  const list = useInfiniteQuery({
    queryKey: lifecycleKeys.backups(params),
    queryFn: ({ pageParam }) => lifecycleApi.backups({ ...params, cursor: pageParam ?? undefined }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const refresh = () => void queryClient.invalidateQueries({ queryKey: qualityKeys.backups });
  const verify = useMutation({
    mutationFn: (backup: QualityBackup) => lifecycleApi.verifyBackup(backup.id),
    onMutate: (backup) => setVerifying(backup.id),
    onSuccess: () => toast.success("Checking the backup", { description: "Its checksum is compared with the original file’s." }),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the check.")),
    onSettled: () => {
      setVerifying(null);
      refresh();
    },
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <div className="grid gap-4" data-testid="backup-manager">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid max-w-2xl gap-1">
          <h2 className="text-lg font-semibold">Backup manager</h2>
          <p className="text-sm text-pretty text-muted-foreground">
            When an upgrade replaces a file, the previous file is kept here so it can be restored. “Protected” is enforced by Sonara, not by your storage provider.
          </p>
        </div>
        {manage && (
          <Button variant="outline" onClick={() => setCleanup(true)} data-testid="backup-cleanup-open">
            Clean up backups
          </Button>
        )}
      </div>
      {summary.isPending ? <ListSkeleton rows={1} /> : summary.isError ? <ErrorState error={summary.error} title="Couldn’t load the summary" onRetry={() => void summary.refetch()} /> : <SummaryPanel summary={summary.data} />}
      <div className="flex flex-wrap items-center gap-2">
        <Select value={state} onValueChange={(v) => setState(v as StateFilter)}>
          <SelectTrigger className="h-9 w-full sm:w-56" aria-label={`${state === "all" ? "All except deleted" : BACKUP_STATE_LABELS[state]}: which backups to show`} data-testid="backup-state">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All except deleted</SelectItem>
            {BACKUP_STATES.map((s) => (
              <SelectItem key={s} value={s}>
                {BACKUP_STATE_LABELS[s]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {list.isPending ? (
        <ListSkeleton rows={3} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the backups" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Archive}
          title={state === "all" ? "No backups yet" : `No backups are ${BACKUP_STATE_LABELS[state].toLowerCase()}`}
          description={state === "all" ? "A backup appears here when an upgrade replaces a file." : undefined}
        />
      ) : (
        <ul className="grid gap-2" aria-label="Backups">
          {items.map((backup) => (
            <BackupRow key={backup.id} backup={backup} verifying={verifying === backup.id} onVerify={() => verify.mutate(backup)} onRestore={() => setRestore(backup)} onDelete={() => setRemove(backup)} />
          ))}
        </ul>
      )}
      {list.hasNextPage && (
        <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
      <ConfirmDialog
        open={remove !== null}
        onOpenChange={(open) => !open && setRemove(null)}
        title="Delete this backup?"
        description={`The backup of “${remove?.track_title ?? "this recording"}” (${remove ? formatOf(remove.original_quality) : ""}) is deleted from ${remove?.location_name ?? "its location"}. The file it holds can’t be restored afterwards.`}
        confirmLabel="Delete backup"
        destructive
        onConfirm={async () => {
          if (!remove) return;
          try {
            await lifecycleApi.deleteBackup(remove.id);
            toast.success("Backup deleted");
            refresh();
          } catch (e) {
            toast.error(errorMessage(e, "Couldn’t delete the backup."));
            throw e;
          }
        }}
      />
      {restore?.track_id && (
        <RollbackDialog trackId={restore.track_id} title={restore.track_title} backupId={restore.id} open onOpenChange={(open) => !open && setRestore(null)} onStarted={() => refresh()} />
      )}
      <BackupCleanupDialog open={cleanup} onOpenChange={setCleanup} />
    </div>
  );
}
