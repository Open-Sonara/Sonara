"use client";

import { useMetadataDialogStore } from "@/stores/metadata-dialog-store";
import { BulkEditDialog } from "./bulk-edit-dialog";
import { TrackEditorDialog } from "./track-editor-dialog";
import { useCanEditMetadata } from "./use-metadata-actions";

/** Mounted once in the app shell; menus and selection toolbars open these through the store. */
export function MetadataDialogs() {
  const dialog = useMetadataDialogStore((s) => s.dialog);
  const close = useMetadataDialogStore((s) => s.close);
  const canEdit = useCanEditMetadata();
  if (!dialog || !canEdit) return null;
  if (dialog.kind === "edit-track") {
    return <TrackEditorDialog key={dialog.trackId} trackId={dialog.trackId} title={dialog.title} open onOpenChange={(open) => !open && close()} />;
  }
  return <BulkEditDialog trackIds={dialog.trackIds} open onOpenChange={(open) => !open && close()} onDone={dialog.onDone} />;
}
