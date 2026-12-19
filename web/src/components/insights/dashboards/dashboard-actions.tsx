"use client";

/** Sonara Insights (Phase 43, 58.35): what can be done with a whole dashboard, from its own page and from the list. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenuItem, DropdownMenuSeparator } from "@/components/ui/dropdown-menu";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { dashboardsApi } from "@/lib/insights/w4/api";
import { NAME_MAX } from "@/lib/insights/w4/dashboard";
import type { Dashboard, DashboardSummary, PortableFile } from "@/lib/insights/w4/types";
import { forgetDashboard, keepDashboard } from "@/lib/insights/w4/use-dashboards";
import { useOpener } from "@/components/ui/use-focus-return";
import { insightsKeys } from "@/lib/insights/keys";

export type DashboardDoing = { what: "details" | "delete"; dashboard: DashboardSummary };

/** Saves a definition in the browser, and says what was left out of it. */
export function saveDefinition({ file, filename, left_out: left }: PortableFile) {
  const url = URL.createObjectURL(new Blob([`${JSON.stringify(file, null, 2)}\n`], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  const where = [...new Set(left.map((l) => l.title ?? "the whole page"))];
  toast.success("Saved the setup as a file", left.length ? { description: `Left out, because only this server knows it: part of the filter of ${where.join(", ")}.` } : undefined);
}

export function DashboardMenuItems({ dashboard, canCreate, start, onCopied }: { dashboard: DashboardSummary; canCreate: boolean; start: (doing: DashboardDoing) => void; onCopied?: (copy: Dashboard) => void }) {
  const client = useQueryClient();
  const { id } = dashboard;
  const failed = (what: string) => (error: unknown) => void toast.error(errorMessage(error, what));
  const first = useMutation({
    mutationFn: () => dashboardsApi.setDefault(id, !dashboard.is_default),
    onSuccess: (next) => {
      // Only one opens first, so the others may have changed too.
      void client.invalidateQueries({ queryKey: insightsKeys.dashboards });
      toast.success(next.is_default ? `“${next.name}” opens first` : "The list opens first");
    },
    onError: failed("Couldn’t change which one opens first."),
  });
  const copy = useMutation({
    mutationFn: () => dashboardsApi.duplicate(id),
    onSuccess: (next) => {
      keepDashboard(client, next);
      toast.success(`Made “${next.name}”`);
      onCopied?.(next);
    },
    onError: failed("Couldn’t duplicate the dashboard."),
  });
  const file = useMutation({ mutationFn: () => dashboardsApi.file(id), onSuccess: saveDefinition, onError: failed("Couldn’t save the file.") });
  return (
    <>
      {canCreate && (
        <>
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => start({ what: "details", dashboard })}>Name and description</DropdownMenuItem>
          <DropdownMenuItem onSelect={() => first.mutate()}>{dashboard.is_default ? "Don’t open it first" : "Open it first"}</DropdownMenuItem>
          <DropdownMenuItem onSelect={() => copy.mutate()}>Duplicate</DropdownMenuItem>
        </>
      )}
      <DropdownMenuItem onSelect={() => file.mutate()}>Save its setup to share</DropdownMenuItem>
      {canCreate && (
        <>
          <DropdownMenuSeparator />
          <DropdownMenuItem variant="destructive" onSelect={() => start({ what: "delete", dashboard })}>
            Delete
          </DropdownMenuItem>
        </>
      )}
    </>
  );
}

export function DashboardDialogs({ doing, onClose, onDeleted }: { doing: DashboardDoing | null; onClose: () => void; onDeleted?: (id: string) => void }) {
  if (doing?.what === "details") return <DetailsDialog key={doing.dashboard.id} dashboard={doing.dashboard} onClose={onClose} />;
  if (doing?.what === "delete") return <DeleteDialog key={doing.dashboard.id} dashboard={doing.dashboard} onClose={onClose} onDeleted={onDeleted} />;
  return null;
}

function DeleteDialog({ dashboard: { id, name }, onClose, onDeleted }: { dashboard: DashboardSummary; onClose: () => void; onDeleted?: (id: string) => void }) {
  const client = useQueryClient();
  const back = useOpener();
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Delete “${name}”?`}
      description="Its widgets go with it. Reports and what you kept of it stay."
      confirmLabel="Delete"
      destructive
      onCloseAutoFocus={back}
      onConfirm={async () => {
        try {
          await dashboardsApi.remove(id);
        } catch (error) {
          if (!isApiError(error) || error.status !== 404) {
            toast.error(errorMessage(error, "Couldn’t delete the dashboard."));
            throw error;
          }
        }
        onDeleted?.(id);
        forgetDashboard(client, id);
        toast.success(`Deleted “${name}”`);
      }}
    />
  );
}

/** The name and what it's for, of a new dashboard or one there is. */
export function NameForm({
  title,
  text,
  name: given = "",
  description: about = "",
  button,
  busy,
  error,
  onSubmit,
  onClose,
}: {
  title: string;
  text: string;
  name?: string;
  description?: string;
  button: string;
  busy: boolean;
  error: unknown;
  onSubmit: (value: { name: string; description: string }) => void;
  onClose: () => void;
}) {
  const [name, setName] = useState(given);
  const [description, setDescription] = useState(about);
  const [tried, setTried] = useState(false);
  const back = useOpener();
  const fields = isApiError(error) ? error.fieldErrors : {};
  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="sm:max-w-md" onCloseAutoFocus={back} data-testid="insights-name-dialog">
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            e.stopPropagation();
            setTried(true);
            if (name.trim()) onSubmit({ name: name.trim(), description: description.trim() });
          }}
        >
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            <DialogDescription>{text}</DialogDescription>
          </DialogHeader>
          <FormField label="Name" error={tried && !name.trim() ? "Give it a name." : (fields.name ?? null)}>
            {(c) => <Input {...c} value={name} maxLength={NAME_MAX} autoFocus dir="auto" onChange={(e) => setName(e.target.value)} />}
          </FormField>
          <FormField label="What it’s for" optional error={fields.description ?? null}>
            {(c) => <Textarea {...c} value={description} maxLength={1000} rows={2} dir="auto" onChange={(e) => setDescription(e.target.value)} />}
          </FormField>
          {error && !fields.name && !fields.description ? (
            <p role="alert" className="text-sm text-destructive">
              {errorMessage(error, "Couldn’t save it.")}
            </p>
          ) : null}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy}>
              {busy ? "Saving…" : button}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function DetailsDialog({ dashboard, onClose }: { dashboard: DashboardSummary; onClose: () => void }) {
  const client = useQueryClient();
  const save = useMutation({
    mutationFn: async (value: { name: string; description: string }) => {
      try {
        return await dashboardsApi.update(dashboard.id, { version: dashboard.version, ...value });
      } catch (error) {
        // Only the name changes here, so what was saved somewhere else stays as it is.
        const current = isApiError(error) && error.status === 409 ? error.details?.current_version : undefined;
        if (typeof current !== "number") throw error;
        return dashboardsApi.update(dashboard.id, { version: current, ...value });
      }
    },
    onSuccess: (next) => {
      keepDashboard(client, next);
      onClose();
    },
  });
  return <NameForm title="Name and description" text="What the dashboard is called in the list." name={dashboard.name} description={dashboard.description} button="Save" busy={save.isPending} error={save.error} onSubmit={(v) => save.mutate(v)} onClose={onClose} />;
}
