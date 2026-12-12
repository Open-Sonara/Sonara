"use client";

/**
 * Sonara Vault (Phase 40), W2: "Move to recycle bin" for recordings, albums, artists and audio files
 * (`POST /vault/recycle-bin/trash`, `library.manage` and `vault.use`). The dialog says what leaves the library,
 * offers to move the files into the library's `.sonara-trash` folder too (`remove_files`; read-only and unmanaged
 * libraries keep theirs where they are) and takes an optional reason. Afterwards a toast offers Undo (a restore,
 * with `vault.restore`) and the way to the recycle bin; files on storage locations or many files move in a `trash`
 * job, which the toast mentions.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import { plural } from "@/lib/vault/entities";
import { recycleApi, recycleKeys, restoreRefusal, type LibraryType, type TrashResult } from "@/lib/vault/recycle";
import { useBinRetention } from "./bin-note";
import { Refusal, useVaultAccess } from "./shared";

/** Whether the person may move library items to the recycle bin (the route needs both permissions). */
export function useCanTrash(): boolean {
  const access = useVaultAccess();
  return access.libraryManage && access.use && !access.demo;
}

const WHAT_LEAVES: Record<LibraryType, string> = {
  track: "The recording leaves the library and won’t play until it’s restored from the recycle bin.",
  album: "The album and its recordings leave the library and won’t play until they’re restored from the recycle bin.",
  artist: "The artist’s recordings (their own and those on their albums) leave the library and won’t play until they’re restored from the recycle bin.",
  audio_file: "This file leaves its recording until it’s restored from the recycle bin.",
};

const FILES_WORD: Record<LibraryType, string> = {
  track: "its files",
  album: "their files",
  artist: "their files",
  audio_file: "the file",
};

export function MoveToBinDialog({
  entityType,
  ids,
  label,
  detail,
  open,
  onOpenChange,
  onMoved,
}: {
  entityType: LibraryType;
  ids: string[];
  /** What's moved, as people know it (a title, an album name, a file name). */
  label: string;
  /** More words for this place (for an audio file: which file the recording plays afterwards). */
  detail?: ReactNode;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onMoved?: (result: TrashResult) => void;
}) {
  const queryClient = useQueryClient();
  const access = useVaultAccess();
  const retention = useBinRetention();
  const [removeFiles, setRemoveFiles] = useState(false);
  const [reason, setReason] = useState("");

  const undo = async (result: TrashResult) => {
    const entryIds = result.entries.map((e) => e.id);
    try {
      if (entryIds.length === 1) await recycleApi.restore(entryIds[0]!);
      else {
        const answer = await recycleApi.restoreMany(entryIds);
        const failed = answer.results.filter((r) => !r.ok);
        if (failed.length) throw new Error(failed[0]!.error ?? "Some couldn’t be restored.");
      }
      await queryClient.invalidateQueries();
      toast.success(`Restored “${label}”.`);
    } catch (error) {
      const refusal = restoreRefusal(error);
      toast.error(refusal ? refusal.title : "Couldn’t undo", { description: refusal ? refusal.text : errorMessage(error) });
    }
  };

  const move = useMutation({
    mutationFn: () => recycleApi.trash({ entity_type: entityType, ids, reason: reason.trim() || null, remove_files: removeFiles }),
    onSuccess: (result) => {
      // Everything that listed it is stale; the page this ran on refreshes or leaves in `onMoved` (refetching a
      // recording that just left the library would only show "not found" on the way out).
      void queryClient.invalidateQueries({ refetchType: "none" });
      void queryClient.invalidateQueries({ queryKey: recycleKeys.all });
      toast.success(`Moved “${label}” to the recycle bin.`, {
        description: (
          <span>
            {result.job ? "Its files are moving to the recycle bin folder in a Vault job. " : ""}
            <Link href="/vault/recycle-bin" className="underline underline-offset-4">
              Open the recycle bin
            </Link>
          </span>
        ),
        action: access.restore || access.manage ? { label: "Undo", onClick: () => void undo(result) } : undefined,
      });
      setReason("");
      setRemoveFiles(false);
      onOpenChange(false);
      onMoved?.(result);
    },
  });

  const keepText = retention
    ? retention.purge_files
      ? `After ${plural(retention.days, "day")} it expires, and files held in the recycle bin folder are deleted.`
      : `After ${plural(retention.days, "day")} it expires but stays restorable until someone deletes it permanently; Sonara never deletes the files on its own.`
    : null;

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (move.isPending) return;
        if (!next) move.reset();
        onOpenChange(next);
      }}
    >
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="vault-trash-dialog">
        <DialogHeader>
          <DialogTitle>Move “{label}” to the recycle bin?</DialogTitle>
          <DialogDescription>
            {WHAT_LEAVES[entityType]} {keepText}
          </DialogDescription>
        </DialogHeader>
        {detail && <div className="text-muted-foreground text-pretty">{detail}</div>}
        <div className="grid gap-1.5">
          <div className="flex items-start gap-3">
            <Checkbox id="vault-trash-remove-files" checked={removeFiles} onCheckedChange={(v) => setRemoveFiles(v === true)} aria-describedby="vault-trash-remove-files-hint" className="mt-0.5" />
            <Label htmlFor="vault-trash-remove-files" className="font-medium">
              Also move {FILES_WORD[entityType]} to the recycle bin folder
            </Label>
          </div>
          <p id="vault-trash-remove-files-hint" className="ps-7 text-[0.8rem] text-muted-foreground text-pretty">
            Files in libraries Sonara manages and can write to move to a .sonara-trash folder in the same library, and back when it’s restored. Read-only and
            unmanaged libraries, and files that compilation parts are cut from, keep them where they are. Left unchecked, the files stay where they are and
            out of the library.
          </p>
        </div>
        <FormField label="Reason" optional hint="Shown in the recycle bin.">
          {(control) => <Input {...control} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} disabled={move.isPending} />}
        </FormField>
        {move.isError && (
          <Refusal title="It wasn’t moved">
            <p>{errorMessage(move.error)}</p>
          </Refusal>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={move.isPending}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={() => move.mutate()} disabled={move.isPending || ids.length === 0}>
            {move.isPending ? "Moving…" : "Move to recycle bin"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
