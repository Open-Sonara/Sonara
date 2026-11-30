"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArchiveRestore, CopyPlus, FolderSync, Pin, PinOff, Star, StarOff, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { AVAILABILITY_HELP, AVAILABILITY_LABELS, COPY_ROLE_LABELS, COPY_STATE_LABELS, copyActions, restoreStatus } from "@/lib/storage/availability";
import type { Availability, CopyOut, TrackStorage } from "@/lib/storage/types";
import { formatBytes, formatDate, formatRelativeTime } from "@/lib/utils/format";
import { useStorageDialogStore } from "@/stores/storage-dialog-store";
import { useCachePin } from "./storage-menu";
import { TierBadge, useCanManageStorage } from "./storage-common";

const AVAILABILITY_TONES: Record<Availability, Tone> = { available: "good", cached: "good", unavailable: "warning", archived: "warning", missing: "bad" };
const KIND_LABELS: Record<string, string> = { local: "this server", s3: "S3", module: "module" };

/** The track page's "Storage" section, for people who manage storage. */
export function TrackStoragePanel({ trackId, title }: { trackId: string; title: string }) {
  const canManage = useCanManageStorage();
  if (!canManage) return null;
  return <TrackStorageSection trackId={trackId} title={title} />;
}

function verifiedText(copy: CopyOut): string {
  if (copy.verify_ok === false) return copy.verified_at ? `Check failed ${formatRelativeTime(copy.verified_at)}` : "Check failed";
  if (copy.verified_at) return `Verified ${formatRelativeTime(copy.verified_at)}`;
  return "Not verified yet";
}

function TrackStorageSection({ trackId, title }: { trackId: string; title: string }) {
  const queryClient = useQueryClient();
  const key = storageKeys.trackStorage(trackId);
  const storage = useQuery({ queryKey: key, queryFn: () => storageApi.trackStorage(trackId), retry: false });
  const openDialog = useStorageDialogStore((s) => s.open);
  const pin = useCachePin();
  const [removing, setRemoving] = useState<CopyOut | null>(null);
  const [restoring, setRestoring] = useState<CopyOut | null>(null);
  const update = (data: TrackStorage | void) => {
    if (data) queryClient.setQueryData(key, data);
    else void queryClient.invalidateQueries({ queryKey: key });
  };
  const prefer = useMutation({
    mutationFn: ({ copy, preferred }: { copy: CopyOut; preferred: boolean }) => storageApi.setPreferredCopy(copy.id as string, preferred),
    onSuccess: (data, { copy, preferred }) => {
      update(data);
      toast.success(preferred ? `${copy.location.name} is preferred for streaming` : `${copy.location.name} is no longer preferred`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the preferred copy.")),
  });
  const selection = { kind: "tracks" as const, ids: [trackId] };

  return (
    <section aria-labelledby="track-storage-title" className="grid gap-2" data-testid="track-storage">
      <h2 id="track-storage-title" className="text-base font-semibold">
        Storage
      </h2>
      {storage.isPending ? (
        <Skeleton className="h-28" />
      ) : storage.isError ? (
        <ErrorState error={storage.error} title="Couldn’t load where this track is stored" onRetry={() => void storage.refetch()} />
      ) : (
        <div className="grid gap-3 rounded-xl border bg-card p-3">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <ToneBadge tone={AVAILABILITY_TONES[storage.data.availability] ?? "neutral"}>
              <span data-testid="track-availability">{AVAILABILITY_LABELS[storage.data.availability] ?? storage.data.availability}</span>
            </ToneBadge>
            <span className="text-xs text-muted-foreground">{AVAILABILITY_HELP[storage.data.availability]}</span>
          </div>

          <ul className="grid gap-2" aria-label="Copies">
            {[storage.data.primary, ...storage.data.copies].map((copy, i) => {
              const actions = copyActions(copy);
              const restore = restoreStatus(copy, formatDate);
              return (
                <li key={copy.id ?? `primary-${i}`} className="grid min-w-0 gap-1.5 rounded-lg border bg-background/40 p-2.5" data-testid="storage-copy">
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="text-sm font-medium">{COPY_ROLE_LABELS[copy.role] ?? copy.role}</span>
                    <span className="min-w-0 truncate text-sm">on {copy.location.name}</span>
                    <TierBadge tier={copy.location.tier} />
                    {copy.preferred && <ToneBadge tone="good">Preferred for streaming</ToneBadge>}
                    {copy.archived && <ToneBadge tone="warning">Archived</ToneBadge>}
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {COPY_STATE_LABELS[copy.state] ?? copy.state} · {verifiedText(copy)}
                    {copy.size_bytes !== null ? ` · ${formatBytes(copy.size_bytes)}` : ""} · {KIND_LABELS[copy.location.kind] ?? copy.location.kind}
                  </p>
                  <p className="min-w-0 font-mono text-[0.7rem] break-all text-muted-foreground">{copy.key}</p>
                  {restore && <p className="text-xs">{restore}</p>}
                  {(actions.prefer || actions.remove || actions.restore) && (
                    <div className="flex flex-wrap gap-1">
                      {actions.prefer && (
                        <Button size="sm" variant="ghost" disabled={prefer.isPending} onClick={() => prefer.mutate({ copy, preferred: actions.prefer === "prefer" })}>
                          {actions.prefer === "prefer" ? <Star aria-hidden /> : <StarOff aria-hidden />}
                          {actions.prefer === "prefer" ? "Prefer for streaming" : "Stop preferring"}
                        </Button>
                      )}
                      {actions.restore && (
                        <Button size="sm" variant="ghost" onClick={() => setRestoring(copy)}>
                          <ArchiveRestore aria-hidden /> Restore…
                        </Button>
                      )}
                      {actions.remove && (
                        <Button size="sm" variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setRemoving(copy)}>
                          <Trash2 aria-hidden /> Remove copy…
                        </Button>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>

          <div className="grid gap-1.5 rounded-lg bg-muted/30 p-2.5" data-testid="track-cache">
            <p className="text-sm font-medium">Server cache</p>
            {storage.data.primary.location.kind === "local" && !storage.data.cache ? (
              <p className="text-xs text-muted-foreground">Stored on this server, so it isn’t cached.</p>
            ) : (
              <>
                <p className="text-xs text-muted-foreground">
                  {storage.data.cache
                    ? `${storage.data.cache.state === "ready" ? "Kept in the cache" : storage.data.cache.state === "downloading" ? "Downloading into the cache" : "The last download into the cache failed"}${storage.data.cache.pinned ? " · pinned: ordinary cleanup won’t remove it" : ""}${storage.data.cache.size_bytes !== null ? ` · ${formatBytes(storage.data.cache.size_bytes)}` : ""}${storage.data.cache.last_access_at ? ` · last played from it ${formatRelativeTime(storage.data.cache.last_access_at)}` : ""}`
                    : "Not in the cache."}
                </p>
                <div>
                  {storage.data.cache?.pinned ? (
                    <Button size="sm" variant="outline" disabled={pin.isPending} onClick={() => pin.mutate({ target: { type: "track", ids: [trackId], label: title }, pin: false })}>
                      <PinOff aria-hidden /> Remove from the server cache
                    </Button>
                  ) : (
                    <Button size="sm" variant="outline" disabled={pin.isPending} onClick={() => pin.mutate({ target: { type: "track", ids: [trackId], label: title }, pin: true })}>
                      <Pin aria-hidden /> Keep in the server cache
                    </Button>
                  )}
                </div>
              </>
            )}
          </div>

          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => openDialog({ kind: "migration", selection, label: title })}>
              <FolderSync aria-hidden /> Move to storage…
            </Button>
            <Button size="sm" variant="outline" onClick={() => openDialog({ kind: "replication", selection, label: title })}>
              <CopyPlus aria-hidden /> Copy to storage…
            </Button>
          </div>
        </div>
      )}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title={`Remove the copy on ${removing?.location.name ?? ""}?`}
        description="Its file is deleted from that location. The primary copy and any other copies stay, and the track doesn’t change."
        confirmLabel="Remove copy"
        destructive
        onConfirm={async () => {
          if (!removing?.id) return;
          try {
            await storageApi.deleteCopy(removing.id);
            update();
            toast.success("Copy removed");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t remove the copy."));
            throw error;
          }
        }}
      />
      {restoring && <RestoreDialog trackId={trackId} copy={restoring} onDone={update} onClose={() => setRestoring(null)} />}
    </section>
  );
}

function RestoreDialog({ trackId, copy, onDone, onClose }: { trackId: string; copy: CopyOut; onDone: (data: TrackStorage) => void; onClose: () => void }) {
  const [days, setDays] = useState(7);
  const valid = Number.isInteger(days) && days >= 1 && days <= 365;
  const restore = useMutation({
    mutationFn: () => (copy.id ? storageApi.restoreCopy(copy.id, days) : storageApi.restoreTrack(trackId, days)),
    onSuccess: (data) => {
      onDone(data);
      toast.success("Restore requested", { description: "The provider brings it back from archive storage; that can take hours." });
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t request the restore.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !restore.isPending && onClose()}>
      <DialogContent className="sm:max-w-sm" data-testid="restore-dialog">
        <DialogHeader>
          <DialogTitle>Restore from archive storage</DialogTitle>
          <DialogDescription>
            The copy on {copy.location.name} becomes readable for a while. The provider decides how long a restore takes, and may charge for it.
          </DialogDescription>
        </DialogHeader>
        <FormField label="Keep it readable for" error={valid ? null : "Enter a whole number of days between 1 and 365."}>
          {(c) => <NumberInput {...c} value={days} onValueChange={setDays} suffix="days" />}
        </FormField>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={restore.isPending}>
            Cancel
          </Button>
          <Button onClick={() => restore.mutate()} disabled={!valid || restore.isPending}>
            {restore.isPending ? "Requesting…" : "Restore"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
