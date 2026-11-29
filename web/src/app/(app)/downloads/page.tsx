"use client";

import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Eraser, Pause, Play, Plus, RotateCw, Trash2 } from "lucide-react";
import { useState, useEffect } from "react";
import { toast } from "sonner";
import { AddDownloadDialog } from "@/components/downloads/add-download-dialog";
import { DownloadRow } from "@/components/downloads/download-row";
import { PageHeader } from "@/components/layout/page-header";
import { RequirePermission } from "@/components/settings/settings-nav";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { downloadsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Download as DownloadJob, DownloadState } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { ACTIVE_DOWNLOAD_STATES, FINISHED_DOWNLOAD_STATES, downloadsPollInterval } from "@/lib/downloads/format";

type Filter = "all" | "active" | "approval" | "failed" | "finished";

// Each tab asks the server for its own states (a big playlist queues hundreds of downloads; filtering one page of
// the list here left most finished ones out), and the tab counts come from the server's totals.
const FILTERS: { value: Filter; label: string; states: readonly DownloadState[] | undefined }[] = [
  { value: "all", label: "All", states: undefined },
  { value: "active", label: "In progress", states: [...ACTIVE_DOWNLOAD_STATES] },
  { value: "approval", label: "Needs approval", states: ["awaiting_approval"] },
  { value: "failed", label: "Failed", states: ["failed"] },
  { value: "finished", label: "Finished", states: [...FINISHED_DOWNLOAD_STATES] },
];

function DownloadManager() {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const canApprove = hasPermission(user, "acquisition.approve");
  const canManage = hasPermission(user, "acquisition.manage");
  const [adding, setAdding] = useState(false);
  const [filter, setFilter] = useState<Filter>("all");
  useEffect(() => {
    // /downloads?filter=approval (linked from the admin overview) opens on the approvals.
    if (new URLSearchParams(window.location.search).get("filter") === "approval") queueMicrotask(() => setFilter("approval"));
  }, []);
  const [busy, setBusy] = useState<string | null>(null);
  const [clearing, setClearing] = useState(false);

  const current = FILTERS.find((f) => f.value === filter)!;
  const downloads = useQuery({
    queryKey: [...queryKeys.downloads, filter],
    queryFn: () => downloadsApi.list(current.states),
    placeholderData: (previous) => previous,
    refetchInterval: (q) => downloadsPollInterval(q.state.data?.counts ?? {}),
  });

  const bulk = async (key: string, label: string, action: () => Promise<unknown>, success: string) => {
    setBusy(key);
    try {
      await action();
      await queryClient.invalidateQueries({ queryKey: queryKeys.downloads });
      toast.success(success);
    } catch (error) {
      toast.error(errorMessage(error, `Couldn’t ${label}.`));
    } finally {
      setBusy(null);
    }
  };

  const items: DownloadJob[] = downloads.data?.items ?? [];
  const totals = downloads.data?.counts ?? {};
  const total = (states: readonly DownloadState[] | undefined) =>
    states ? states.reduce((sum, s) => sum + (totals[s] ?? 0), 0) : Object.values(totals).reduce((sum, n) => sum + (n ?? 0), 0);
  const shown = current.states ? items.filter((d) => current.states!.includes(d.state)) : items;
  const count = (f: (typeof FILTERS)[number]) => total(f.states);
  const failed = totals.failed ?? 0;
  const finished = total([...FINISHED_DOWNLOAD_STATES]);
  const everything = total(undefined);
  const paused = downloads.data?.paused ?? false;

  return (
    <div className="grid min-w-0 gap-4 pt-4">
      <PageHeader
        title="Downloads"
        description="Music acquired from sources an administrator has authorized, added to your managed library."
        actions={
          <Button onClick={() => setAdding(true)}>
            <Plus aria-hidden /> Add download
          </Button>
        }
      />

      {paused && (
        <div role="status" className="flex flex-wrap items-center gap-3 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="downloads-paused">
          <Pause className="size-4 text-warning" aria-hidden />
          <p className="flex-1">The download queue is paused. Queued jobs wait until it’s resumed.</p>
          {canManage && (
            <Button size="sm" variant="outline" disabled={busy === "resume"} onClick={() => void bulk("resume", "resume the queue", downloadsApi.resume, "Queue resumed")}>
              <Play aria-hidden /> Resume
            </Button>
          )}
        </div>
      )}

      {everything > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <Tabs value={filter} onValueChange={(v) => setFilter(v as Filter)} className="min-w-0">
            <TabsList className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit">
              {FILTERS.map((f) => (
                <TabsTrigger key={f.value} value={f.value} className="flex-none">
                  {f.label} <span className="ml-1 tabular-nums text-muted-foreground">{count(f)}</span>
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
          <div className="ml-auto flex flex-wrap gap-2">
            {failed > 0 && (
              <Button size="sm" variant="outline" disabled={busy === "retry"} onClick={() => void bulk("retry", "retry failed downloads", downloadsApi.retryFailed, "Retrying failed downloads")}>
                <RotateCw aria-hidden /> Retry failed
              </Button>
            )}
            {finished > 0 && (
              <Button size="sm" variant="outline" disabled={busy === "clear"} onClick={() => void bulk("clear", "clear finished downloads", downloadsApi.clear, "Cleared finished downloads")}>
                <Eraser aria-hidden /> Clear finished
              </Button>
            )}
            {canManage && everything > 0 && (
              <Button size="sm" variant="outline" disabled={busy === "clear-all"} onClick={() => setClearing(true)}>
                <Trash2 aria-hidden /> Clear all
              </Button>
            )}
            {canManage && !paused && (
              <Button size="sm" variant="outline" disabled={busy === "pause"} onClick={() => void bulk("pause", "pause the queue", downloadsApi.pause, "Queue paused")}>
                <Pause aria-hidden /> Pause queue
              </Button>
            )}
          </div>
        </div>
      )}

      {downloads.isPending ? (
        <ListSkeleton rows={3} />
      ) : downloads.isError ? (
        <ErrorState error={downloads.error} title="Couldn’t load downloads" onRetry={() => void downloads.refetch()} />
      ) : everything === 0 ? (
        <EmptyState
          icon={Download}
          title="No downloads yet"
          description={
            <>
              Downloads fetch audio from YouTube into your managed library, but only from videos, playlists or channels an administrator has
              authorized. Add a single video here, or use{" "}
              <Link href="/imports" className="font-medium text-foreground underline-offset-4 hover:underline">
                Imports
              </Link>{" "}
              to bring in a playlist and download only what you’re missing.
            </>
          }
          action={
            <Button onClick={() => setAdding(true)}>
              <Plus aria-hidden /> Add download
            </Button>
          }
        />
      ) : shown.length === 0 ? (
        <EmptyState icon={Download} title={`No ${current.label.toLowerCase()} downloads`} />
      ) : (
        <ul className="divide-y rounded-2xl border bg-card" aria-label="Downloads">
          {shown.map((job) => (
            <DownloadRow key={job.id} job={job} canApprove={canApprove} />
          ))}
        </ul>
      )}
      <AddDownloadDialog open={adding} onOpenChange={setAdding} />
      <ConfirmDialog
        open={clearing}
        onOpenChange={setClearing}
        title="Clear the whole download list?"
        description="Running downloads stop, and everything else is removed from the list: queued, waiting for approval, failed and finished. Files already in your library stay. Subscriptions with automatic downloads queue what they still miss at their next sync."
        confirmLabel="Clear all"
        destructive
        onConfirm={() => bulk("clear-all", "clear the download list", downloadsApi.clearAll, "Download list cleared")}
      />
    </div>
  );
}

export default function DownloadsPage() {
  return (
    <RequirePermission permission="acquisition.request">
      <DownloadManager />
    </RequirePermission>
  );
}
