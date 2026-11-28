"use client";

import { useMetadataDialogStore } from "@/stores/metadata-dialog-store";
import { AnalysisDialog } from "./analysis-panel";
import { BulkEditDialog } from "./bulk-edit-dialog";
import { TrackEditorDialog } from "./track-editor-dialog";
import { TrackExtrasDialog } from "@/components/videos/track-videos";
import { useCanEditMetadata } from "./use-metadata-actions";

/** Mounted once in the app shell; menus and selection toolbars open these through the store. */
export function MetadataDialogs() {
  const dialog = useMetadataDialogStore((s) => s.dialog);
  const close = useMetadataDialogStore((s) => s.close);
  const canEdit = useCanEditMetadata();
  if (!dialog) return null;
  // Audio analysis is readable by everyone who can browse; editing needs metadata.edit.
  if (dialog.kind === "analysis") {
    return <AnalysisDialog key={dialog.trackId} trackId={dialog.trackId} title={dialog.title} open onOpenChange={(open) => !open && close()} />;
  }
  if (dialog.kind === "videos" || dialog.kind === "identifiers") {
    return <TrackExtrasDialog key={`${dialog.trackId}-${dialog.kind}`} trackId={dialog.trackId} title={dialog.title} tab={dialog.kind} onClose={close} />;
  }
  if (!canEdit) return null;
  if (dialog.kind === "edit-track") {
    return <TrackEditorDialog key={dialog.trackId} trackId={dialog.trackId} title={dialog.title} open onOpenChange={(open) => !open && close()} />;
  }
  return <BulkEditDialog trackIds={dialog.trackIds} open onOpenChange={(open) => !open && close()} onDone={dialog.onDone} />;
}
