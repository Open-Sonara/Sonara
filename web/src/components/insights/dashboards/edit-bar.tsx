"use client";

/** Sonara Insights (Phase 43, 58.35): the bar over a dashboard that is being changed, and what to do when it was saved elsewhere. */
import { Plus, Undo2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { errorMessage } from "@/lib/api/errors";
import { MAX_SECTIONS } from "@/lib/insights/w4/dashboard";

export function EditBar({
  what = "dashboard",
  changed,
  outdated,
  saving,
  canUndo,
  sections,
  onConflict,
  onAdd,
  onSection,
  onUndo,
  onDiscard,
  onSave,
}: {
  what?: "dashboard" | "report";
  changed: boolean;
  outdated: boolean;
  saving: boolean;
  canUndo: boolean;
  /** null: there are none to add (a report). */
  sections: number | null;
  onConflict: () => void;
  onAdd: () => void;
  onSection?: () => void;
  onUndo: () => void;
  onDiscard: () => void;
  onSave: () => void;
}) {
  return (
    <div className="sticky top-2 z-30 grid gap-2 rounded-xl border bg-background p-2 print:hidden" role="group" aria-label={`Changing the ${what}`} data-testid="dashboard-editbar">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <Button variant="outline" onClick={onAdd} data-testid="dashboard-add-widget">
          <Plus aria-hidden /> Widget
        </Button>
        {sections !== null && (
          <Button variant="outline" onClick={onSection} disabled={sections >= MAX_SECTIONS} data-testid="dashboard-add-section">
            <Plus aria-hidden /> Section
          </Button>
        )}
        <Button variant="ghost" size="icon" onClick={onUndo} disabled={!canUndo} aria-label="Undo">
          <Undo2 aria-hidden />
        </Button>
        <span className="hidden text-sm text-muted-foreground sm:inline" role="status">
          {changed ? "Not saved yet" : ""}
        </span>
        <div className="ml-auto flex gap-2">
          <Button variant="ghost" onClick={onDiscard} data-testid="dashboard-discard">
            {changed ? "Discard" : "Done"}
          </Button>
          <Button onClick={onSave} disabled={!changed || saving} data-testid="dashboard-save">
            {saving ? "Saving…" : "Save"}
          </Button>
        </div>
      </div>
      {outdated && (
        <p className="px-1 text-sm text-pretty">
          This {what} was saved somewhere else since you began.{" "}
          <button type="button" className="rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring" onClick={onConflict}>
            Choose what to keep
          </button>
        </p>
      )}
    </div>
  );
}

/** Two people (or two windows) changed it: nobody's work is thrown away without being asked. */
export function ConflictDialog({
  open,
  busy,
  error,
  what = "dashboard",
  onClose,
  onOver,
  onCopy,
  onTheirs,
}: {
  open: boolean;
  busy: boolean;
  error: unknown;
  what?: "dashboard" | "report";
  onClose: () => void;
  onOver: () => void;
  onCopy: () => void;
  onTheirs: () => void;
}) {
  return (
    <Dialog open={open} onOpenChange={(next) => !next && !busy && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="insights-conflict">
        <DialogHeader>
          <DialogTitle>Saved somewhere else</DialogTitle>
          <DialogDescription>This {what} was saved in another window or on another device after you began. Your changes are still here. What should be kept?</DialogDescription>
        </DialogHeader>
        <div className="grid gap-2">
          <Button variant="outline" onClick={onCopy} disabled={busy}>
            Both: save mine as a new {what}
          </Button>
          <Button variant="outline" onClick={onOver} disabled={busy}>
            Mine: save over the other one
          </Button>
          <Button variant="outline" onClick={onTheirs} disabled={busy}>
            The other one: throw mine away
          </Button>
        </div>
        {error ? (
          <p role="alert" className="text-sm text-destructive">
            {errorMessage(error, "Couldn’t save it.")}
          </p>
        ) : null}
        <DialogFooter>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Go on editing
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
