"use client";

import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { runModuleAction, useModuleActionStore } from "./action-store";
import { ModuleBlocks } from "./blocks";

export { requestModuleAction } from "./action-store";

/** Confirmation for actions that ask for it, and the dialog for answers with blocks. Mounted once in the app shell. */
export function ModuleActionHost() {
  const pending = useModuleActionStore((s) => s.pending);
  const result = useModuleActionStore((s) => s.result);
  const close = useModuleActionStore((s) => s.close);
  return (
    <>
      <ConfirmDialog
        open={Boolean(pending)}
        onOpenChange={(o) => !o && close()}
        title={pending ? `${pending.title}?` : ""}
        description={pending?.confirm || `${pending?.moduleName ?? "The module"} will do this right away.`}
        confirmLabel={pending?.title ?? "Continue"}
        destructive={Boolean(pending?.destructive)}
        onConfirm={async () => {
          if (pending) await runModuleAction(pending);
        }}
      />
      <Dialog open={Boolean(result)} onOpenChange={(o) => !o && close()}>
        <DialogContent className="max-h-[88dvh] overflow-y-auto sm:max-w-lg" data-testid="module-action-result">
          <DialogHeader>
            <DialogTitle>{result?.title}</DialogTitle>
            <DialogDescription>
              {result?.message} <span className="text-muted-foreground">· {result?.moduleName}</span>
            </DialogDescription>
          </DialogHeader>
          {result && <ModuleBlocks moduleId={result.moduleId} moduleName={result.moduleName} blocks={result.blocks} headingLevel={3} />}
          <DialogFooter>
            <Button onClick={close}>Done</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
