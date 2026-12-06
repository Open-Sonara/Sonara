"use client";

import { useQueryClient } from "@tanstack/react-query";
import { History, Loader2, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { ACTIVE_SCAN_STATES, ScanAllButtons, useScans } from "@/components/library/scan-controls";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { PathText } from "@/components/ui/path-text";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { scansApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Scan } from "@/lib/api/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { SettingsSection } from "./settings-section";

const STATE_BADGE: Record<Scan["state"], { label: string; variant: "default" | "secondary" | "outline" | "destructive" }> = {
  queued: { label: "Queued", variant: "outline" },
  running: { label: "Running", variant: "default" },
  completed: { label: "Completed", variant: "secondary" },
  failed: { label: "Failed", variant: "destructive" },
  cancelled: { label: "Cancelled", variant: "outline" },
};

const TRIGGER_LABEL: Record<string, string> = {
  manual: "started manually",
  scheduled: "scheduled",
  setup: "during setup",
  root_added: "folder added",
  watch: "file change detected",
  migration: "adopted by a migration",
};

function ScanRow({ scan }: { scan: Scan }) {
  const queryClient = useQueryClient();
  const [cancelling, setCancelling] = useState(false);
  const active = ACTIVE_SCAN_STATES.has(scan.state);
  const badge = STATE_BADGE[scan.state] ?? STATE_BADGE.queued;
  const cancel = async () => {
    setCancelling(true);
    try {
      const updated = await scansApi.cancel(scan.id);
      queryClient.setQueryData<{ items: Scan[] }>(queryKeys.scans, (old) =>
        old ? { items: old.items.map((s) => (s.id === updated.id ? updated : s)) } : old,
      );
      toast.success("Scan cancelled");
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t cancel the scan."));
    } finally {
      setCancelling(false);
    }
  };
  return (
    <li className="grid min-w-0 gap-2 p-4" data-testid="scan-row">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        {active && <Loader2 className="size-4 animate-spin text-brand" aria-hidden />}
        <span className="text-sm font-medium">{scan.root?.name ?? "All folders"}</span>
        <Badge variant={badge.variant}>{badge.label}</Badge>
        <span className="text-xs text-muted-foreground">
          {scan.kind === "full" ? "Full rescan" : "Incremental"} · {TRIGGER_LABEL[scan.trigger] ?? scan.trigger} ·{" "}
          <span title={formatDateTime(scan.created_at)}>{formatRelativeTime(scan.started_at ?? scan.created_at)}</span>
        </span>
        {active && (
          <Button size="xs" variant="ghost" className="ml-auto" onClick={() => void cancel()} disabled={cancelling}>
            <X aria-hidden /> Cancel
          </Button>
        )}
      </div>
      <p className="text-xs tabular-nums text-muted-foreground" aria-live={active ? "polite" : undefined}>
        {scan.files_seen.toLocaleString()} seen · {scan.files_added.toLocaleString()} added · {scan.files_updated.toLocaleString()} updated ·{" "}
        {scan.files_missing.toLocaleString()} missing
        {(scan.files_moved ?? 0) > 0 && <> · {(scan.files_moved ?? 0).toLocaleString()} moved</>}
        {scan.errors > 0 && <span className="text-destructive"> · {scan.errors.toLocaleString()} error{scan.errors === 1 ? "" : "s"}</span>}
        {scan.finished_at && scan.started_at && (
          <> · took {Math.max(1, Math.round((Date.parse(scan.finished_at) - Date.parse(scan.started_at)) / 1000))} s</>
        )}
      </p>
      {scan.message && scan.state === "failed" && <p className="text-xs text-destructive">{scan.message}</p>}
      {scan.error_samples.length > 0 && (
        <details className="min-w-0 text-xs">
          <summary className="cursor-pointer rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
            Show {scan.error_samples.length === scan.errors ? "" : `${scan.error_samples.length} of ${scan.errors} `}errors
          </summary>
          <ul className="mt-2 grid min-w-0 gap-1.5 rounded-lg bg-muted/60 p-2">
            {scan.error_samples.map((sample, i) => (
              <li key={`${sample.path}-${i}`} className="grid min-w-0 gap-0.5">
                <PathText path={sample.path} wrap className="text-foreground" />
                <span className="text-muted-foreground">{sample.error}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}

/** Scan controls and recent scans (requires `library.scan`). */
export function LibraryScans() {
  const scans = useScans();
  return (
    <SettingsSection
      title="Scans"
      description="Scans find new, changed and removed files. Incremental scans skip unchanged files; a full rescan re-reads every file’s tags."
      footer={<ScanAllButtons size="sm" />}
    >
      {scans.isPending ? (
        <ListSkeleton rows={2} />
      ) : scans.isError ? (
        <ErrorState error={scans.error} title="Couldn’t load scan history" onRetry={() => void scans.refetch()} />
      ) : scans.data.items.length === 0 ? (
        <EmptyState icon={History} title="No scans yet" description="Scans run when a folder is added, on the schedule in Server settings, or when you start one." />
      ) : (
        <ul className="divide-y rounded-xl border" aria-label="Recent scans">
          {scans.data.items.map((scan) => (
            <ScanRow key={scan.id} scan={scan} />
          ))}
        </ul>
      )}
    </SettingsSection>
  );
}
