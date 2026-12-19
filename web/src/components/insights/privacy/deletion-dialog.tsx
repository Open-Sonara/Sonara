"use client";

/**
 * Sonara Insights (Phase 43), W5: the question before something goes for good. It says what, stays open until it's done, says
 * when Sonara Vault backs it up first, and keeps a refusal where the question was asked. Mount it to ask.
 */
import { type ReactNode, useState } from "react";
import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { protectionText, runProtected } from "@/lib/vault/protected-action";
import { useFocusReturn } from "@/components/ui/use-focus-return";
import { WRAPS } from "./told";

export interface DeletionDialogProps<T> {
  title: string;
  description: ReactNode;
  children?: ReactNode;
  confirmLabel: string;
  /** While it runs. */
  busyLabel?: string;
  /** It can't be confirmed yet. */
  waiting?: boolean;
  send: (options: { waitForProtection: boolean }) => Promise<T>;
  /** A refusal that isn't the end of it: what to say instead. The question stays, with whatever it asks by then. */
  onRefused?: (error: unknown) => Promise<string | null>;
  onDone: (result: T) => void;
  onClose: () => void;
  /** Where the focus goes when what opened this is gone. */
  focusInstead?: () => HTMLElement | null | undefined;
  testId: string;
}

export function DeletionDialog<T>({ title, description, children, confirmLabel, busyLabel = "Deleting…", waiting = false, send, onRefused, onDone, onClose, focusInstead, testId }: DeletionDialogProps<T>) {
  const [busy, setBusy] = useState(false);
  const [protecting, setProtecting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const focus = useFocusReturn(focusInstead);

  const confirm = async () => {
    setBusy(true);
    setProblem(null);
    try {
      onDone(await runProtected(send, () => setProtecting(true)));
      onClose();
    } catch (error) {
      setProblem((await onRefused?.(error)) ?? protectionText(error) ?? errorMessage(error, "That didn’t work. Nothing was deleted."));
    } finally {
      setBusy(false);
      setProtecting(false);
    }
  };
  return (
    <AlertDialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <AlertDialogContent className="max-h-[calc(100dvh-1.5rem)] overflow-y-auto overscroll-contain data-[size=default]:max-w-[calc(100vw-1.5rem)] data-[size=default]:sm:max-w-lg" data-testid={testId} {...focus}>
        <AlertDialogHeader className="place-items-start text-left">
          <AlertDialogTitle className="text-balance">{title}</AlertDialogTitle>
          <AlertDialogDescription className="text-pretty">{description}</AlertDialogDescription>
        </AlertDialogHeader>
        {children && <div className="grid min-w-0 gap-3 text-sm">{children}</div>}
        <p role="status" className="text-sm text-muted-foreground empty:hidden">
          {protecting ? "Sonara Vault backs it up first. This can take a few minutes." : ""}
        </p>
        {problem && (
          <p role="alert" className="text-sm text-destructive" data-testid="deletion-problem">
            {problem}
          </p>
        )}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
          {/* No AlertDialogAction: that would close it before it's done. */}
          <Button variant="destructive" className={WRAPS} disabled={busy || waiting} onClick={() => void confirm()} data-testid={`${testId}-confirm`}>
            {busy ? busyLabel : confirmLabel}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
