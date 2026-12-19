"use client";

/** Sonara Insights (Phase 43, 58.38): what can be done with a whole report, from its own page and from the list. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenuItem, DropdownMenuSeparator } from "@/components/ui/dropdown-menu";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { reportsApi } from "@/lib/insights/w4/api";
import type { Report, ReportSummary } from "@/lib/insights/w4/types";
import { useOpener } from "@/components/ui/use-focus-return";
import { forgetReport, keepReport } from "@/lib/insights/w4/use-reports";
import { NameForm, saveDefinition } from "../dashboards/dashboard-actions";
import { useChangeReport } from "./report-settings";

export type ReportDoing = { what: "details" | "delete"; report: ReportSummary };

export function ReportMenuItems({ report, canCreate, start, onCopied }: { report: ReportSummary; canCreate: boolean; start: (doing: ReportDoing) => void; onCopied?: (copy: Report) => void }) {
  const client = useQueryClient();
  const failed = (what: string) => (error: unknown) => void toast.error(errorMessage(error, what));
  const turn = useChangeReport(report, (next) => toast.success(next.enabled ? `“${next.name}” is made by itself again` : `“${next.name}” isn’t made by itself any more`));
  const copy = useMutation({
    mutationFn: () => reportsApi.duplicate(report.id),
    onSuccess: (next) => {
      keepReport(client, next);
      toast.success(`Made “${next.name}”`, { description: "It isn’t made by itself until you turn that on." });
      onCopied?.(next);
    },
    onError: failed("Couldn’t duplicate the report."),
  });
  const file = useMutation({ mutationFn: () => reportsApi.file(report.id), onSuccess: saveDefinition, onError: failed("Couldn’t save the file.") });
  return (
    <>
      {canCreate && (
        <>
          <DropdownMenuItem onSelect={() => start({ what: "details", report })}>Name and description</DropdownMenuItem>
          {report.schedule && (
            <DropdownMenuItem onSelect={() => turn.mutate({ enabled: !report.enabled }, { onError: failed("Couldn’t change this.") })}>{report.enabled ? "Stop making it by itself" : "Make it by itself again"}</DropdownMenuItem>
          )}
          <DropdownMenuItem onSelect={() => copy.mutate()}>Duplicate</DropdownMenuItem>
        </>
      )}
      <DropdownMenuItem onSelect={() => file.mutate()}>Save its setup to share</DropdownMenuItem>
      {canCreate && (
        <>
          <DropdownMenuSeparator />
          <DropdownMenuItem variant="destructive" onSelect={() => start({ what: "delete", report })}>
            Delete
          </DropdownMenuItem>
        </>
      )}
    </>
  );
}

export function ReportDialogs({ doing, onClose, onDeleted }: { doing: ReportDoing | null; onClose: () => void; onDeleted?: () => void }) {
  if (doing?.what === "details") return <Details key={doing.report.id} report={doing.report} onClose={onClose} />;
  if (doing?.what === "delete") return <Delete key={doing.report.id} report={doing.report} onClose={onClose} onDeleted={onDeleted} />;
  return null;
}

function Details({ report, onClose }: { report: ReportSummary; onClose: () => void }) {
  const save = useChangeReport(report, onClose);
  return (
    <NameForm
      title="Name and description"
      text="What the report is called in the list and on what is made."
      name={report.name}
      description={report.description}
      button="Save"
      busy={save.isPending}
      error={save.error}
      onSubmit={(v) => save.mutate(v)}
      onClose={onClose}
    />
  );
}

function Delete({ report: { id, name, recipients }, onClose, onDeleted }: { report: ReportSummary; onClose: () => void; onDeleted?: () => void }) {
  const client = useQueryClient();
  const back = useOpener();
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Delete “${name}”?`}
      description={`What was made of it goes too, except for those you always keep.${recipients > 0 ? " The people who get it can’t open it any more." : ""}`}
      confirmLabel="Delete"
      destructive
      onCloseAutoFocus={back}
      onConfirm={async () => {
        try {
          await reportsApi.remove(id);
        } catch (error) {
          if (!isApiError(error) || error.status !== 404) {
            toast.error(errorMessage(error, "Couldn’t delete the report."));
            throw error;
          }
        }
        onDeleted?.();
        forgetReport(client, id);
        toast.success(`Deleted “${name}”`);
      }}
    />
  );
}
