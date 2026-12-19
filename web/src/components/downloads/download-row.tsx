"use client";

import { useRouter } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Check, Disc3, Download as DownloadIcon, ExternalLink, Info, Loader2, Play, RotateCw, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { downloadsApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Download } from "@/lib/api/types";
import {
  ACTIVE_DOWNLOAD_STATES,
  DOWNLOAD_STATE_LABELS,
  canCancel,
  canRetry,
  failureExplanation,
  formatEta,
  formatSpeed,
  jobTitle,
  progressPercent,
  retryCountdown,
  sizeLabel,
} from "@/lib/downloads/format";
import type { SplitDownload } from "@/lib/compilations/split";
import { providerName } from "@/lib/services/services";
import { playTracks } from "@/lib/library/play";
import { formatDuration, formatRelativeTime } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { DownloadSplitLine } from "./download-split";

const STATE_TONE: Partial<Record<Download["state"], string>> = {
  completed: "border-success/40 text-success",
  failed: "border-destructive/40 text-destructive",
  awaiting_approval: "border-warning/50 text-warning",
  downloading: "border-brand/40 text-brand-text",
};

export function DownloadStateChip({ state }: { state: Download["state"] }) {
  return (
    <span className={cn("inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium", STATE_TONE[state] ?? "border-border text-muted-foreground")} data-testid="download-state">
      {ACTIVE_DOWNLOAD_STATES.has(state) && state !== "queued" && <Loader2 className="size-3 animate-spin" aria-hidden />}
      {DOWNLOAD_STATE_LABELS[state] ?? state}
    </span>
  );
}

export function DownloadRow({
  job,
  canApprove,
  selected,
  onSelectedChange,
}: {
  job: Download;
  canApprove: boolean;
  selected?: boolean;
  onSelectedChange?: (selected: boolean) => void;
}) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const percent = progressPercent(job.progress);
  const failure = job.state === "failed" || job.failure_kind === "disk_full" ? failureExplanation(job.failure_kind) : null;
  const countdown = retryCountdown(job.next_attempt_at);
  const title = jobTitle(job);
  const speed = formatSpeed(job.speed_bps);
  const eta = formatEta(job.eta_s);
  const size = sizeLabel(job.bytes_done, job.bytes_total);
  const moving = job.state === "downloading";

  const run = async (label: string, action: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await action();
      await queryClient.invalidateQueries({ queryKey: queryKeys.downloads });
    } catch (error) {
      toast.error(errorMessage(error, `Couldn’t ${label}.`));
    } finally {
      setBusy(false);
    }
  };

  const openTrack = async (mode: "play" | "album") => {
    if (!job.result_track_id) return;
    try {
      const track = await tracksApi.get(job.result_track_id);
      if (mode === "play") playTracks([track], 0, { context: { type: "library", id: null }, source: { kind: "library" } });
      else if (track.album) router.push(`/albums/${track.album.id}`);
    } catch (error) {
      toast.error(errorMessage(error, "That track isn’t available."));
    }
  };

  return (
    <li className="grid min-w-0 gap-3 p-4 sm:grid-cols-[2.75rem_minmax(0,1fr)_auto]" data-testid="download-row">
      <div className="hidden size-11 place-items-center rounded-md bg-muted text-muted-foreground sm:grid" aria-hidden>
        {job.state === "completed" ? <Disc3 className="size-5" /> : <DownloadIcon className="size-5" />}
      </div>
      <div className="grid min-w-0 gap-1.5">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {onSelectedChange && (
            <Checkbox checked={selected ?? false} onCheckedChange={(on) => onSelectedChange(on === true)} aria-label={`Select ${title}`} />
          )}
          <span className="min-w-0 truncate text-sm font-medium" title={title}>
            {title}
          </span>
          <DownloadStateChip state={job.state} />
        </div>
        <p className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted-foreground">
          {(job.artist || job.uploader) && <span className="truncate">{job.artist ?? job.uploader}</span>}
          {job.duration_s ? <span>· {formatDuration(job.duration_s)}</span> : null}
          <a href={job.source_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 rounded-sm outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
            · {providerName(job.provider)} <ExternalLink className="size-3" aria-hidden />
          </a>
          <span>· added {formatRelativeTime(job.created_at)}</span>
          {job.priority !== 0 && <span>· priority {job.priority > 0 ? `+${job.priority}` : job.priority}</span>}
          {job.attempts > 0 && (
            <span>
              · attempt {job.attempts}/{job.max_attempts}
            </span>
          )}
        </p>
        {(moving || (percent !== null && ACTIVE_DOWNLOAD_STATES.has(job.state))) && (
          <div className="grid gap-1">
            <div
              className="h-1.5 overflow-hidden rounded-full bg-muted"
              role="progressbar"
              aria-label={`Download progress for ${title}`}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent ?? undefined}
            >
              <div className="h-full rounded-full bg-brand transition-[width] duration-500" style={{ width: `${percent ?? 0}%` }} />
            </div>
            <p className="text-xs tabular-nums text-muted-foreground">
              {[percent !== null ? `${percent}%` : null, size, speed, eta ? `${eta} left` : null].filter(Boolean).join(" · ")}
            </p>
          </div>
        )}
        {job.message && job.state !== "failed" && <p className="text-xs text-muted-foreground">{job.message}</p>}
        {(job as SplitDownload).split && <DownloadSplitLine split={(job as SplitDownload).split!} state={job.state} />}
        {failure && (
          <div className="flex min-w-0 items-start gap-1.5 text-xs">
            <span className={job.failure_kind === "disk_full" || failure.retriesAutomatically ? "text-warning" : "text-destructive"}>{failure.title}</span>
            <Popover>
              <PopoverTrigger className="rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring" aria-label={`What “${failure.title}” means`}>
                <Info className="size-3.5" aria-hidden />
              </PopoverTrigger>
              <PopoverContent className="w-72 text-xs">
                <p className="font-medium">{failure.title}</p>
                <p className="mt-1 text-muted-foreground">{failure.detail}</p>
                {job.message && <p className="mt-2 break-words font-mono text-[0.7rem] text-muted-foreground">{job.message}</p>}
              </PopoverContent>
            </Popover>
            {countdown && failure.retriesAutomatically && <span className="text-muted-foreground">· {countdown}</span>}
          </div>
        )}
        {!failure && countdown && job.state === "queued" && <p className="text-xs text-muted-foreground">Temporary problem · {countdown}</p>}
      </div>
      <div className="flex flex-wrap items-center gap-1 sm:justify-end">
        {job.state === "completed" && job.result_track_id && (
          <>
            <Button size="sm" variant="outline" onClick={() => void openTrack("play")} aria-label={`Play ${title}`}>
              <Play aria-hidden /> Play
            </Button>
            <Button size="sm" variant="ghost" onClick={() => void openTrack("album")}>
              Go to album
            </Button>
          </>
        )}
        {job.state === "awaiting_approval" && canApprove && (
          <Button size="sm" onClick={() => void run("approve the download", () => downloadsApi.approve(job.id))} disabled={busy}>
            <Check aria-hidden /> Approve
          </Button>
        )}
        {(job.state === "queued" || job.state === "awaiting_approval") && (
          <>
            <Button size="icon-sm" variant="ghost" aria-label={`Raise priority of ${title}`} disabled={busy || job.priority >= 10} onClick={() => void run("change the priority", () => downloadsApi.priority(job.id, Math.min(10, job.priority + 1)))}>
              <ArrowUp aria-hidden />
            </Button>
            <Button size="icon-sm" variant="ghost" aria-label={`Lower priority of ${title}`} disabled={busy || job.priority <= -10} onClick={() => void run("change the priority", () => downloadsApi.priority(job.id, Math.max(-10, job.priority - 1)))}>
              <ArrowDown aria-hidden />
            </Button>
          </>
        )}
        {canRetry(job.state) && (
          <Button size="sm" variant="outline" onClick={() => void run("retry the download", () => downloadsApi.retry(job.id))} disabled={busy}>
            <RotateCw aria-hidden /> Retry
          </Button>
        )}
        {canCancel(job.state) && (
          <Button size="sm" variant="ghost" onClick={() => void run("cancel the download", () => downloadsApi.cancel(job.id))} disabled={busy} aria-label={`Cancel ${title}`}>
            <X aria-hidden /> Cancel
          </Button>
        )}
      </div>
    </li>
  );
}
