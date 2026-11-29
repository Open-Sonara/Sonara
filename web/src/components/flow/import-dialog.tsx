"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileUp, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { canManageFlow } from "@/lib/flow/flow-access";
import { readFlowFile } from "@/lib/flow/flow-file";
import type { FlowFile, FlowImportReview, FlowWorkflow } from "@/lib/flow/types";
import { ImportReview } from "./import-review";
import { noteFlowError } from "./flow-status";

export const IMPORT_PROMISE = "Imported workflows never run until you review and enable them.";

function FileSummary({ file }: { file: FlowFile }) {
  const user = useCurrentUser();
  const rows = [
    { label: "Name", value: file.name },
    file.description ? { label: "Description", value: file.description } : null,
    { label: "Version", value: file.version || "—" },
    file.author ? { label: "Author", value: file.author } : null,
    { label: "Steps", value: String(file.graph.nodes.length) },
    file.min_sonara ? { label: "Needs Sonara", value: `${file.min_sonara} or newer` } : null,
  ].filter((r): r is { label: string; value: string } => r !== null);
  return (
    <div className="grid gap-2 rounded-xl border bg-background/40 p-3" data-testid="flow-import-file">
      <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto_1fr]">
        {rows.map((r) => (
          <div key={r.label} className="contents">
            <dt className="text-muted-foreground">{r.label}</dt>
            <dd className="min-w-0 break-words">{r.value}</dd>
          </div>
        ))}
      </dl>
      {file.scope === "system" && (
        <p className="text-xs text-muted-foreground">
          It’s a system workflow file.{canManageFlow(user) ? "" : " Only people who manage Flow can have system workflows; the server decides how it’s imported for you."}
        </p>
      )}
    </div>
  );
}

/**
 * Import a `.sonara-flow.json` file: it's checked here, then the server imports it switched off and reviews it
 * (permissions, irreversible changes, outside calls, missing modules, fields to fill in again).
 */
export function FlowImportDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const inputId = useId();
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const [file, setFile] = useState<FlowFile | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [result, setResult] = useState<{ workflow: FlowWorkflow; review: FlowImportReview } | null>(null);
  const importing = useMutation({
    mutationFn: (f: FlowFile) => flowApi.importFile(f),
    onSuccess: (r) => {
      setResult(r);
      void queryClient.invalidateQueries({ queryKey: flowKeys.lists });
      toast.success(`Imported “${r.workflow.name}”. It’s off until you enable it.`);
    },
    onError: (error) => {
      noteFlowError(error);
      setProblem(errorMessage(error, "Couldn’t import the workflow."));
    },
  });
  const reset = () => {
    setFile(null);
    setProblem(null);
    setResult(null);
    importing.reset();
  };
  const close = (next: boolean) => {
    if (importing.isPending) return;
    if (!next) reset();
    onOpenChange(next);
  };
  const pick = async (picked: File | undefined) => {
    setProblem(null);
    setFile(null);
    if (!picked) return;
    const check = await readFlowFile(picked);
    if (check.ok) setFile(check.file);
    else setProblem(check.error);
  };
  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="flow-import-dialog">
        <DialogHeader>
          <DialogTitle>{result ? `Review “${result.workflow.name}”` : "Import a workflow"}</DialogTitle>
          <DialogDescription>{result ? "It was imported switched off. Here’s what to check before you turn it on." : "Choose a .sonara-flow.json file someone exported or shared."}</DialogDescription>
        </DialogHeader>
        <p className="flex items-start gap-2 rounded-xl border bg-muted/40 p-3 text-sm" data-testid="flow-import-promise">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
          <span>
            <span className="font-medium">{IMPORT_PROMISE}</span> Open it, fill in the fields it asks for, publish, then turn it on.
          </span>
        </p>
        {result ? (
          <>
            <ImportReview review={result.review} graph={result.workflow.draft} user={user} />
            <DialogFooter>
              <Button variant="outline" onClick={() => close(false)}>
                Close
              </Button>
              <Button asChild>
                <Link href={`/flow/${result.workflow.id}`} onClick={() => close(false)}>
                  Open to review
                </Link>
              </Button>
            </DialogFooter>
          </>
        ) : (
          <>
            <div className="grid gap-1.5">
              <Label htmlFor={inputId}>Workflow file</Label>
              <Input
                id={inputId}
                type="file"
                accept=".json,application/json"
                onChange={(e) => void pick(e.target.files?.[0])}
                aria-invalid={problem ? true : undefined}
                aria-describedby={problem ? `${inputId}-error` : undefined}
                data-testid="flow-import-input"
              />
              {problem && (
                <p id={`${inputId}-error`} role="alert" className="text-sm text-destructive">
                  {problem}
                </p>
              )}
            </div>
            {file && <FileSummary file={file} />}
            <DialogFooter>
              <Button variant="outline" onClick={() => close(false)} disabled={importing.isPending}>
                Cancel
              </Button>
              <Button onClick={() => file && importing.mutate(file)} disabled={!file || importing.isPending}>
                <FileUp aria-hidden /> {importing.isPending ? "Importing…" : "Import"}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
