"use client";

import { useSyncExternalStore } from "react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SHORTCUTS, formatKeys } from "@/lib/flow/editor/shortcuts";

const noop = () => () => {};
const isMac = () => /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

/** True on Apple devices (⌘ instead of Ctrl). */
export function useIsMac(): boolean {
  return useSyncExternalStore(noop, isMac, () => false);
}

/** The "Keyboard shortcuts" dialog (also opened with ?). */
export function ShortcutsDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const mac = useIsMac();
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Keyboard shortcuts</DialogTitle>
          <DialogDescription>They work while the canvas or a step has focus (not while typing in a field).</DialogDescription>
        </DialogHeader>
        <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-2 text-sm">
          {SHORTCUTS.map((s) => (
            <div key={s.id} className="contents">
              <dt>{s.label}</dt>
              <dd className="flex flex-wrap justify-end gap-1">
                {s.keys.map((k) => (
                  <kbd key={k} className="rounded border bg-muted px-1.5 py-0.5 font-mono text-xs">
                    {formatKeys(k, mac)}
                  </kbd>
                ))}
              </dd>
            </div>
          ))}
          <div className="contents">
            <dt>Select several steps</dt>
            <dd className="flex flex-wrap justify-end gap-1">
              <kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono text-xs">Shift+click</kbd>
              <kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono text-xs">Shift+drag</kbd>
            </dd>
          </div>
          <div className="contents">
            <dt>Move the selected steps</dt>
            <dd className="flex justify-end">
              <kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono text-xs">Arrow keys</kbd>
            </dd>
          </div>
        </dl>
      </DialogContent>
    </Dialog>
  );
}
