"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CopyPlus, FolderSync, HardDrive, Pin, PinOff } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import type { MenuKit } from "@/components/library/menu-kit";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { dropdownKit } from "@/components/library/menu-kit";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { jobHref } from "@/lib/storage/jobs";
import { ROLE_INFO } from "@/lib/storage/rules";
import type { MediaPin, MigrationJob, ReplicaRole, ReplicationJob, Selection } from "@/lib/storage/types";
import { useStorageDialogStore, type StorageJobDialog } from "@/stores/storage-dialog-store";
import { DeleteSourceWarning, locationLabel, useCanManageStorage, useStorageLocations, writableLocations } from "./storage-common";

export type StorageTargetType = "track" | "album" | "artist" | "playlist";

export interface StorageTarget {
  type: StorageTargetType;
  ids: string[];
  /** Shown in toasts and the dialog: a title, a name or "3 tracks". */
  label: string;
}

/** The selection a job gets for a menu's target. */
export function selectionFor(target: Pick<StorageTarget, "type" | "ids">): Selection {
  const kind = ({ track: "tracks", album: "albums", artist: "artists", playlist: "playlists" } as const)[target.type];
  return { kind, ids: target.ids };
}

/** The body of /storage/cache/pin and /unpin for a menu's target. */
export function pinBodyFor(target: Pick<StorageTarget, "type" | "ids">): MediaPin {
  if (target.type === "track") return { track_ids: target.ids };
  if (target.type === "album") return { album_id: target.ids[0] };
  if (target.type === "artist") return { artist_id: target.ids[0] };
  return { playlist_id: target.ids[0] };
}

/** "Keep in the server cache" and "Remove from the server cache", with toasts that say what happened. */
export function useCachePin() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ target, pin }: { target: StorageTarget; pin: boolean }) => {
      const body = pinBodyFor(target);
      if (pin) {
        const r = await storageApi.pin(body);
        return { pin, count: r.pinned + r.queued, queued: r.queued, target };
      }
      const r = await storageApi.unpin(body);
      return { pin, count: r.unpinned, queued: 0, target };
    },
    onSuccess: ({ pin, count, queued, target }) => {
      void queryClient.invalidateQueries({ queryKey: storageKeys.cache });
      if (target.type === "track") for (const id of target.ids) void queryClient.invalidateQueries({ queryKey: storageKeys.trackStorage(id) });
      const files = (n: number) => `${n.toLocaleString("en-US")} ${n === 1 ? "file" : "files"}`;
      if (pin) {
        if (count === 0) toast.info("Nothing to keep: these files are stored on this server already.");
        else toast.success(`Keeping ${files(count)} in the server cache`, { description: queued ? `${queued.toLocaleString("en-US")} still downloading. Ordinary cache cleanup won’t remove them.` : "Ordinary cache cleanup won’t remove them." });
      } else if (count === 0) toast.info("None of these were kept in the server cache.");
      else toast.success(`${files(count)} no longer kept in the server cache`, { description: "They can be removed by ordinary cache cleanup now." });
    },
    onError: (e, { pin }) => toast.error(errorMessage(e, pin ? "Couldn’t keep these in the server cache." : "Couldn’t remove these from the server cache.")),
  });
}

function StorageItems({ kit, target }: { kit: MenuKit; target: StorageTarget }) {
  const pin = useCachePin();
  const open = useStorageDialogStore((s) => s.open);
  const selection = selectionFor(target);
  return (
    <>
      <kit.Item disabled={pin.isPending} onSelect={() => pin.mutate({ target, pin: true })}>
        <Pin aria-hidden /> Keep in the server cache
      </kit.Item>
      <kit.Item disabled={pin.isPending} onSelect={() => pin.mutate({ target, pin: false })}>
        <PinOff aria-hidden /> Remove from the server cache
      </kit.Item>
      <kit.Separator />
      <kit.Item onSelect={() => open({ kind: "migration", selection, label: target.label })}>
        <FolderSync aria-hidden /> Move to storage…
      </kit.Item>
      <kit.Item onSelect={() => open({ kind: "replication", selection, label: target.label })}>
        <CopyPlus aria-hidden /> Copy to storage…
      </kit.Item>
    </>
  );
}

/** "Storage ▸" for track, album, artist and playlist menus; only for people who manage storage. */
export function StorageMenuItems({ kit, target, separator = true }: { kit: MenuKit; target: StorageTarget; separator?: boolean }) {
  const canManage = useCanManageStorage();
  if (!canManage || target.ids.length === 0) return null;
  return (
    <>
      {separator && <kit.Separator />}
      <kit.Sub>
        <kit.SubTrigger>
          <HardDrive aria-hidden /> Storage
        </kit.SubTrigger>
        <kit.SubContent className="w-60">
          <StorageItems kit={kit} target={target} />
        </kit.SubContent>
      </kit.Sub>
    </>
  );
}

/** The selection toolbar's "Storage" button: the same actions for the selected tracks. */
export function StorageSelectionMenu({ trackIds }: { trackIds: string[] }) {
  const canManage = useCanManageStorage();
  if (!canManage || trackIds.length === 0) return null;
  const n = trackIds.length;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button size="sm" variant="ghost">
          <HardDrive aria-hidden /> Storage
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-60">
        <StorageItems kit={dropdownKit} target={{ type: "track", ids: trackIds, label: `${n.toLocaleString("en-US")} ${n === 1 ? "track" : "tracks"}` }} />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Mounted once in the app shell: the dialog the menus open. */
export function StorageDialogs() {
  const dialog = useStorageDialogStore((s) => s.dialog);
  const close = useStorageDialogStore((s) => s.close);
  if (!dialog) return null;
  return <StorageJobDialogView key={`${dialog.kind}:${dialog.selection.kind}:${(dialog.selection.ids ?? []).join(",")}`} dialog={dialog} onClose={close} />;
}

/** Picks a destination and options, creates the migration or replication for the selection, then opens its page. */
function StorageJobDialogView({ dialog, onClose }: { dialog: StorageJobDialog; onClose: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const locations = useStorageLocations();
  const targets = writableLocations(locations.data?.items);
  const [destination, setDestination] = useState<string>("");
  const [role, setRole] = useState<ReplicaRole>("secondary");
  const [verify, setVerify] = useState<"checksum" | "size">("checksum");
  const [deleteSource, setDeleteSource] = useState(false);
  const move = dialog.kind === "migration";
  const create = useMutation({
    mutationFn: (): Promise<MigrationJob | ReplicationJob> => {
      const base = { selection: dialog.selection, destination_location_id: destination, verify };
      return move ? storageApi.createMigration({ ...base, delete_source: deleteSource }) : storageApi.createReplication({ ...base, role });
    },
    onSuccess: (job) => {
      void queryClient.invalidateQueries({ queryKey: ["storage", move ? "migrations" : "replications"] });
      toast.success(move ? "Migration created" : "Replication created", { description: "Review the estimate, then start it." });
      onClose();
      router.push(jobHref(dialog.kind, job.id));
    },
    onError: (e) => toast.error(errorMessage(e, move ? "Couldn’t create the migration." : "Couldn’t create the replication.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !create.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-md" data-testid="storage-job-dialog">
        <DialogHeader>
          <DialogTitle>{move ? "Move to storage" : "Copy to storage"}</DialogTitle>
          <DialogDescription>
            {move
              ? `Moves the files of “${dialog.label}” to another location. They keep their place in playlists, likes and history. Sonara estimates first; nothing moves until you start it.`
              : `Keeps an extra copy of the files of “${dialog.label}” on another location. Copies don’t show up as separate songs. Sonara estimates first; nothing is copied until you start it.`}
          </DialogDescription>
        </DialogHeader>
        {locations.isError ? (
          <p className="text-sm text-destructive">{errorMessage(locations.error, "Couldn’t load the storage locations.")}</p>
        ) : !locations.isPending && targets.length === 0 ? (
          <p className="text-sm text-muted-foreground">No storage location can take files yet. Add one under Settings, Storage, and enable it.</p>
        ) : (
          <div className="grid gap-4">
            <FormField label="Destination">
              {(c) => (
                <SelectField
                  {...c}
                  value={destination}
                  placeholder={locations.isPending ? "Loading…" : "Choose a storage location"}
                  onValueChange={setDestination}
                  options={targets.map((l) => ({ value: l.id, label: locationLabel(l) }))}
                />
              )}
            </FormField>
            {!move && (
              <FormField label="Kind of copy" hint={ROLE_INFO[role].description}>
                {(c) => (
                  <SelectField<ReplicaRole>
                    {...c}
                    value={role}
                    onValueChange={setRole}
                    options={(["secondary", "backup", "replica"] as const).map((r) => ({ value: r, label: ROLE_INFO[r].label }))}
                  />
                )}
              </FormField>
            )}
            <FormField label="Check each copy by">
              {(c) => (
                <SelectField
                  {...c}
                  value={verify}
                  onValueChange={setVerify}
                  options={[
                    { value: "checksum", label: "Checksum (recommended)" },
                    { value: "size", label: "Size only" },
                  ]}
                />
              )}
            </FormField>
            {move && (
              <div className="grid gap-2">
                <SwitchRow
                  className="py-0"
                  title="Delete the source after moving"
                  description="Off: the old copies stay as secondary copies, so you can roll back."
                  control={(p) => <Switch {...p} checked={deleteSource} onCheckedChange={setDeleteSource} />}
                />
                {deleteSource && <DeleteSourceWarning />}
              </div>
            )}
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={create.isPending}>
            Cancel
          </Button>
          <Button onClick={() => create.mutate()} disabled={!destination || create.isPending}>
            {create.isPending ? "Creating…" : move ? "Create migration" : "Create replication"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
