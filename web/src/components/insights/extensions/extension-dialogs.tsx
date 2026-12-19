"use client";

/**
 * Sonara Insights (Phase 43, 58.51): letting a module have something of yours (which totals, with which settings), taking it
 * back, and looking at what its widget or report says.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { toast } from "sonner";
import { ConfigFields } from "@/components/modules/config-fields";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ConfigFieldSpec } from "@/lib/api/types";
import { extensionsApi } from "@/lib/insights/w4/api";
import type { InsightsExtension } from "@/lib/insights/w4/types";
import { extensionChanged, useExtensionContent } from "@/lib/insights/w4/use-extensions";
import { configBody, configControls, configDraft } from "@/lib/modules/modules";
import { formatDateTime } from "@/lib/utils/format";
import { ModuleParts } from "../dashboards/widget-body";

interface DialogProps {
  extension: InsightsExtension;
  onClose: () => void;
  /** Where the focus goes: what was pressed may be gone by then. */
  onCloseAutoFocus: (event: Event) => void;
}

/** What somebody should know before they say yes. */
function whatItGets({ kind, module_name: name, inputs }: InsightsExtension): string {
  if (kind === "export") return `${name} makes the file, so it gets what is in it: the names and numbers of the chart or list you save, and only when you save one this way.`;
  if (inputs.length) return `${name} gets only what you tick here: totals, never single plays. It may have less to show without some of it.`;
  return `${name} gets no numbers of yours, only that you use this.`;
}

/** Turning one on, or changing what it gets. */
export function AllowDialog({ extension, onClose, onCloseAutoFocus }: DialogProps) {
  const id = useId();
  const client = useQueryClient();
  const fields = extension.fields as unknown as Record<string, ConfigFieldSpec>;
  const [inputs, setInputs] = useState<readonly string[]>(extension.chosen_inputs);
  const [draft, setDraft] = useState(() => configDraft(fields, extension.settings));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const controls = configControls(fields);
  const save = useMutation({
    mutationFn: (settings: Record<string, unknown>) => extensionsApi.turnOn(extension.module_id, extension.key, { inputs: [...inputs], settings }),
    onSuccess: async (next) => {
      await extensionChanged(client, extension.id, next);
      toast.success(extension.allowed ? "Saved" : `“${extension.label}” is on`);
      onClose();
    },
    onError: (error) => {
      const found: Record<string, string> = {};
      for (const [field, messages] of Object.entries(isApiError(error) ? error.fields : {})) {
        const name = field.replace(/^settings\./, "");
        found[name in fields ? name : "all"] = messages.join(" ");
      }
      setErrors(Object.keys(found).length ? found : { all: errorMessage(error, "Couldn’t save it.") });
    },
  });
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-md" onCloseAutoFocus={onCloseAutoFocus} data-testid="extension-dialog">
        <form
          noValidate
          className="grid min-w-0 gap-5"
          onSubmit={(e) => {
            e.preventDefault();
            if (save.isPending) return;
            const { values, errors: found } = configBody(fields, draft);
            setErrors(found);
            // What is left empty is left out, so the module's own default counts
            if (Object.keys(found).length === 0) save.mutate(Object.fromEntries(Object.entries(values).filter(([, v]) => v !== null)));
          }}
        >
          <DialogHeader>
            <DialogTitle className="pr-6 break-words">{extension.allowed ? `What “${extension.label}” gets` : `Turn on “${extension.label}”?`}</DialogTitle>
            <DialogDescription>{whatItGets(extension)}</DialogDescription>
          </DialogHeader>
          {extension.inputs.length > 0 && (
            <fieldset className="grid gap-3">
              <legend className="sr-only">What it may have</legend>
              {extension.inputs.map((input) => (
                <div key={input.id} className="flex items-start gap-3">
                  <Checkbox
                    id={`${id}-${input.id}`}
                    className="mt-0.5"
                    checked={inputs.includes(input.id)}
                    onCheckedChange={(on) => setInputs(on === true ? [...inputs, input.id] : inputs.filter((i) => i !== input.id))}
                    aria-describedby={`${id}-${input.id}-text`}
                  />
                  <div className="grid min-w-0 gap-0.5">
                    <Label htmlFor={`${id}-${input.id}`}>{input.label}</Label>
                    <p id={`${id}-${input.id}-text`} className="text-[0.8rem] text-pretty text-muted-foreground">
                      {input.description}
                    </p>
                  </div>
                </div>
              ))}
            </fieldset>
          )}
          {controls.length > 0 && <ConfigFields controls={controls} draft={draft} errors={errors} onChange={(key, value) => setDraft((d) => ({ ...d, [key]: value }))} />}
          {extension.allowed && extension.kind !== "export" && <p className="text-sm text-pretty text-muted-foreground">After a change it is asked again, and what it said before is deleted.</p>}
          {errors.all && (
            <p role="alert" className="text-sm text-destructive">
              {errors.all}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={save.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={save.isPending} data-testid="extension-save">
              {save.isPending ? "Saving…" : extension.allowed ? "Save" : "Turn on"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function TurnOffDialog({ extension, onClose, onCloseAutoFocus }: DialogProps) {
  const client = useQueryClient();
  const { label, module_name: name, kind } = extension;
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Turn off “${label}”?`}
      description={
        kind === "export"
          ? `${name} isn’t offered for your files any more. Files you have stay. What ${name} kept itself is up to its makers.`
          : `${name} isn’t asked about you any more, and what it said is deleted here. Widgets with it stay where they are and say that it’s off. What ${name} kept itself is up to its makers.`
      }
      confirmLabel="Turn off"
      onCloseAutoFocus={onCloseAutoFocus}
      onConfirm={async () => {
        try {
          await extensionsApi.turnOff(extension.module_id, extension.key);
        } catch (error) {
          toast.error(errorMessage(error, "Couldn’t turn it off."));
          throw error;
        }
        await extensionChanged(client, extension.id, { allowed: false, chosen_inputs: [], settings: {}, computed_at: null, warning: null });
        toast.success(`“${label}” is off`);
      }}
    />
  );
}

/** What a widget or a report of a module says about the last days. */
export function ContentDialog({ extension, onClose, onCloseAutoFocus }: DialogProps) {
  const { content, again, days } = useExtensionContent(extension);
  const ask = useMutation({ mutationFn: again, onError: (error) => toast.error(errorMessage(error, "Couldn’t ask it again.")) });
  const said = content.data;
  const waiting = Boolean(said?.job_id) || ask.isPending;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-2xl" onCloseAutoFocus={onCloseAutoFocus} data-testid="extension-content">
        <DialogHeader>
          <DialogTitle className="pr-6 break-words" dir="auto">
            {said?.title || extension.label}
          </DialogTitle>
          <DialogDescription>
            From {extension.module_name}, about the last {days} days. Sonara doesn’t check it.
          </DialogDescription>
        </DialogHeader>
        {content.isError && !said ? (
          <ErrorState error={content.error} title="Couldn’t load this" onRetry={() => void content.refetch()} className="p-3" />
        ) : !said || (waiting && said.blocks.length === 0) ? (
          <div role="status" className="grid gap-2">
            <span className="text-sm text-muted-foreground">Asking {extension.module_name}…</span>
            <Skeleton className="h-32 rounded-lg" aria-hidden />
          </div>
        ) : said.blocks.length > 0 ? (
          <div className="grid gap-4" aria-busy={waiting || undefined}>
            <ModuleParts content={said} level={3} />
          </div>
        ) : (
          <p className="rounded-lg border border-dashed px-4 py-3 text-sm text-muted-foreground">{said.warning?.message ?? (said.status === "ready" ? `${extension.module_name} has nothing to show for these days.` : "It can’t be asked now.")}</p>
        )}
        <DialogFooter className="sm:items-center">
          <p role="status" className="text-xs text-pretty text-muted-foreground sm:mr-auto">
            {said && said.blocks.length > 0 && (waiting ? "Asking again…" : said.computed_at ? `Said ${formatDateTime(said.computed_at)}${said.warning?.message ? `. ${said.warning.message}` : ""}` : null)}
          </p>
          {extension.can_refresh && (
            <Button type="button" variant="outline" onClick={() => ask.mutate()} disabled={waiting || !said}>
              Ask again
            </Button>
          )}
          <Button type="button" onClick={onClose}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
