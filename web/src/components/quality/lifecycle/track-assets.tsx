"use client";

/**
 * Sonara Quality (Phase 36), QL: a recording's assets on its track page: the file playing now, other versions,
 * previous (retired) files and their backups, an upgrade or rollback in progress, and the actions Make preferred
 * (change the preferred asset) and Restore (bring a previous file back). Never paths. Phase 40: a present file can
 * go to Sonara Vault's recycle bin (`library.manage` and `vault.use`); a file in the bin shows as such, and a
 * Vault-backed backup says Vault holds it.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { qualityKeys } from "@/lib/quality/api";
import {
  ASSET_ROLE_LABELS,
  BACKUP_STATE_LABELS,
  assetRole,
  backupTone,
  canMakePreferred,
  canRestore,
  formatOf,
  lifecycleApi,
  lifecycleKeys,
  restorableBackup,
  retentionText,
  type AssetRole,
  type QualityAsset,
} from "@/lib/quality/lifecycle";
import type { QualityJob } from "@/lib/quality/types";
import { formatBytes, formatDate } from "@/lib/utils/format";
import { MoveToBinDialog, useCanTrash } from "@/components/vault/recovery/trash-action";
import { LifecycleJobProgress } from "./job-progress";
import { RollbackDialog } from "./rollback-dialog";

const ROLE_TONES: Record<AssetRole, Tone> = { playing: "good", available: "neutral", previous: "neutral", trashed: "warning", missing: "bad" };

function BackupLine({ asset }: { asset: QualityAsset }) {
  const backup = asset.backups[0];
  if (!backup) {
    return asset.status === "retired" ? <p className="text-sm text-muted-foreground">No backup: this file can’t be restored.</p> : null;
  }
  return (
    <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
      <span>Backup</span>
      <ToneBadge tone={backupTone(backup.state)}>{BACKUP_STATE_LABELS[backup.state]}</ToneBadge>
      <span>{retentionText(backup, new Date(), formatDate)}</span>
      {backup.vault_backed ? <span>held by Sonara Vault{backup.location_name ? ` on ${backup.location_name}` : ""}</span> : backup.location_name && <span>on {backup.location_name}</span>}
      {!backup.reachable && backup.state !== "deleted" && <span className="text-destructive">Its location can’t be reached right now.</span>}
    </p>
  );
}

function AssetRow({
  asset,
  busy,
  pinned,
  onPrefer,
  onClearPin,
  onRestore,
  onTrash,
}: {
  asset: QualityAsset;
  busy: boolean;
  pinned: boolean;
  onPrefer: () => void;
  onClearPin: () => void;
  onRestore: () => void;
  /** "Move to recycle bin", when the person may and the file is present. */
  onTrash?: () => void;
}) {
  const user = useCurrentUser();
  const role = assetRole(asset);
  const details = [
    asset.library_root ? `${asset.library_root.name}${asset.library_root.read_only ? " (read-only)" : ""}` : null,
    asset.size_bytes ? formatBytes(asset.size_bytes) : null,
    asset.integrity_status && asset.integrity_status !== "unknown" ? `Integrity: ${asset.integrity_status}` : null,
    asset.acquired_at ? `Added ${formatDate(asset.acquired_at)}` : `Added ${formatDate(asset.created_at)}`,
  ].filter(Boolean);
  return (
    <li className="grid gap-2 rounded-xl border p-3" data-testid="quality-asset" data-asset-id={asset.id}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{formatOf(asset)}</span>
        <ToneBadge tone={ROLE_TONES[role]}>{ASSET_ROLE_LABELS[role]}</ToneBadge>
        {asset.preferred && <ToneBadge tone="neutral">Chosen</ToneBadge>}
      </div>
      <p className="text-sm text-muted-foreground">{details.join(" · ")}</p>
      {asset.status_detail && role !== "playing" && <p className="text-sm text-muted-foreground">{asset.status_detail}</p>}
      <BackupLine asset={asset} />
      <div className="flex flex-wrap gap-2">
        {canMakePreferred(asset, user, busy) && (
          <Button variant="outline" size="sm" onClick={onPrefer}>
            Make preferred
          </Button>
        )}
        {canRestore(asset, user, busy) && (
          <Button variant="outline" size="sm" onClick={onRestore}>
            Restore this file
          </Button>
        )}
        {asset.preferred && pinned && hasPermission(user, "quality.manage") && !busy && (
          <Button variant="ghost" size="sm" onClick={onClearPin}>
            Let Sonara choose
          </Button>
        )}
        {onTrash && (
          <Button variant="outline" size="sm" onClick={onTrash}>
            Move to recycle bin
          </Button>
        )}
      </div>
    </li>
  );
}

/** What moving a file to the recycle bin does to its recording's playback. */
function trashText(asset: QualityAsset, items: QualityAsset[]): string {
  if (!asset.primary) return "It isn’t the file playing now, so the recording keeps playing as it does.";
  const others = items.filter((a) => a.id !== asset.id && a.status === "present").length;
  return others > 0
    ? "It’s the file playing now: the recording plays another of its files afterwards."
    : "It’s the recording’s only file that plays: the recording won’t play until the file is restored.";
}

export function TrackAssetsPanel({ trackId, title }: { trackId: UUID; title: string }) {
  const queryClient = useQueryClient();
  const [prefer, setPrefer] = useState<QualityAsset | null>(null);
  const [restore, setRestore] = useState<QualityAsset | null>(null);
  const [cancelling, setCancelling] = useState<UUID | null>(null);
  const canTrash = useCanTrash();
  const [trashing, setTrashing] = useState<QualityAsset | null>(null);
  const assets = useQuery({
    queryKey: lifecycleKeys.assets(trackId),
    queryFn: () => lifecycleApi.trackAssets(trackId),
    // Real-time events refresh it; while a job runs, poll as well so the progress keeps moving without them.
    refetchInterval: (q) => (q.state.data?.active_jobs.length ? 3000 : false),
  });
  const refresh = () => void queryClient.invalidateQueries({ queryKey: qualityKeys.track(trackId) });
  const choose = useMutation({
    mutationFn: (audioFileId: UUID | null) => lifecycleApi.setPreferred(trackId, audioFileId),
    onSuccess: (_, audioFileId) => {
      refresh();
      toast.success(audioFileId ? "This file plays from now on" : "Sonara chooses the file again");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the preferred file.")),
  });
  const cancel = async (job: QualityJob) => {
    if (!job.candidate_id) return;
    setCancelling(job.id);
    try {
      await lifecycleApi.cancelUpgrade(job.candidate_id);
      toast.success("Upgrade cancelled", { description: "What it started was undone; the current file stays." });
      refresh();
    } catch (e) {
      toast.error(errorMessage(e, "Couldn’t cancel the upgrade."));
    } finally {
      setCancelling(null);
    }
  };
  if (assets.isPending) return <ListSkeleton rows={2} />;
  if (assets.isError) return <ErrorState error={assets.error} title="Couldn’t load the recording’s files" onRetry={() => void assets.refetch()} />;
  const data = assets.data;
  const busy = data.active_jobs.length > 0;
  return (
    <div className="grid gap-2" data-testid="quality-assets">
      {data.active_jobs.map((job) => (
        <LifecycleJobProgress key={job.id} job={job} onCancel={(j) => void cancel(j)} cancelling={cancelling === job.id} />
      ))}
      {data.items.length === 0 ? (
        <EmptyState title="No files" description="This recording has no audio file in the library." />
      ) : (
        <ul className="grid gap-2" aria-label={`Files of “${title}”`}>
          {data.items.map((asset) => (
            <AssetRow
              key={asset.id}
              asset={asset}
              busy={busy || choose.isPending}
              pinned={data.preferred_audio_file_id !== null}
              onPrefer={() => setPrefer(asset)}
              onClearPin={() => choose.mutate(null)}
              onRestore={() => setRestore(asset)}
              onTrash={canTrash && !busy && asset.status === "present" ? () => setTrashing(asset) : undefined}
            />
          ))}
        </ul>
      )}
      <ConfirmDialog
        open={prefer !== null}
        onOpenChange={(open) => !open && setPrefer(null)}
        title="Play this file from now on?"
        description={`Everyone hears ${prefer ? formatOf(prefer) : "this file"} for “${title}”. The other files stay, and you can change it back here.`}
        confirmLabel="Make preferred"
        onConfirm={() => (prefer ? choose.mutateAsync(prefer.id) : undefined)}
      />
      {trashing && (
        <MoveToBinDialog
          entityType="audio_file"
          ids={[trashing.id]}
          label={`${title} (${formatOf(trashing)})`}
          detail={trashText(trashing, data.items)}
          open
          onOpenChange={(open) => !open && setTrashing(null)}
          onMoved={refresh}
        />
      )}
      {restore && (
        <RollbackDialog
          trackId={trackId}
          title={title}
          audioFileId={restore.id}
          backupId={restorableBackup(restore)?.id}
          open
          onOpenChange={(open) => !open && setRestore(null)}
        />
      )}
    </div>
  );
}
