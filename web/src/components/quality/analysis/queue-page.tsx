"use client";

/**
 * Sonara Quality (Phase 36), QA: the Analysis Queue (`/quality/analysis`): analysis and verification jobs running or
 * waiting, and the files awaiting analysis (never analyzed, changed since, an older analysis, couldn't be read or
 * failed), each of which can be analyzed now.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, Pause, Play, X } from "lucide-react";
import { toast } from "sonner";
import { LoadMore } from "@/components/library/cards";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { analysisApi, analysisKeys, JOB_KIND_LABELS, jobStatusText, labelOf, QUEUE_REASON_LABELS, type QueueItem } from "@/lib/quality/analysis";
import { qualityJobsApi, qualityKeys } from "@/lib/quality/api";
import type { QualityJob } from "@/lib/quality/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { FfmpegMissing, FileTitle, IntegrityBadge, useAnalysisActions, useCanManageQuality } from "./common";

export function QueuePage() {
  const health = useQuery({ queryKey: analysisKeys.health, queryFn: analysisApi.health });
  const queue = useInfiniteQuery({
    queryKey: analysisKeys.queue,
    queryFn: ({ pageParam }) => analysisApi.queue({ cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: (q) => ((q.state.data?.pages[0]?.active_jobs.length ?? 0) > 0 ? 5_000 : false),
  });
  const first = queue.data?.pages[0];
  const rows = queue.data?.pages.flatMap((p) => p.items) ?? [];
  const ffmpeg = health.data?.ffmpeg ?? true;

  return (
    <div className="grid min-w-0 gap-6" data-testid="analysis-queue">
      <PageIntro
        title="Analysis queue"
        description="Files waiting to be analyzed or verified, and the jobs working on them. Jobs read each file once, give way to playback and wait when a file’s storage doesn’t answer."
      />
      {!ffmpeg && <FfmpegMissing />}
      {queue.isPending ? (
        <ListSkeleton rows={4} />
      ) : queue.isError ? (
        <ErrorState error={queue.error} title="Couldn’t load the queue" onRetry={() => void queue.refetch()} />
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-3 sm:max-w-md" data-testid="queue-counts">
            <div className="grid rounded-xl border p-3">
              <dt className="text-xs text-muted-foreground">Awaiting analysis</dt>
              <dd className="text-lg font-semibold tabular-nums">{(first?.counts.awaiting_analysis ?? 0).toLocaleString("en-US")}</dd>
            </div>
            <div className="grid rounded-xl border p-3">
              <dt className="text-xs text-muted-foreground">Never verified</dt>
              <dd className="text-lg font-semibold tabular-nums">{(first?.counts.awaiting_verification ?? 0).toLocaleString("en-US")}</dd>
            </div>
          </dl>
          {health.data && (
            <p className="text-sm text-muted-foreground">
              {health.data.scans.analysis_enabled || health.data.scans.verification_enabled
                ? "Scheduled checks work through these files in the background, within their window and limits."
                : "Scheduled checks are off, so files are only analyzed when someone asks. Administrators turn them on in the Quality settings."}
            </p>
          )}
          <SettingsSection title="Jobs">
            {first && first.active_jobs.length > 0 ? (
              <ul className="grid gap-2" aria-label="Jobs" data-testid="queue-jobs">
                {first.active_jobs.map((job) => (
                  <JobRow key={job.id} job={job} />
                ))}
              </ul>
            ) : (
              <p className="text-sm text-muted-foreground" data-testid="queue-jobs">
                No analysis or verification is running.
              </p>
            )}
          </SettingsSection>
          <SettingsSection title="Waiting for analysis" description="Newest first.">
            {rows.length === 0 ? (
              <EmptyState icon={AudioLines} title="Every file is analyzed" description="Files appear here when they’re added or change, or after a new version of the analysis." />
            ) : (
              <>
                <ul className="grid gap-1.5" aria-label="Files waiting for analysis" data-testid="queue-items">
                  {rows.map((item) => (
                    <QueueRow key={item.audio_file_id} item={item} ffmpeg={ffmpeg} />
                  ))}
                </ul>
                <LoadMore hasMore={Boolean(queue.hasNextPage)} loading={queue.isFetchingNextPage} onLoad={() => void queue.fetchNextPage()} />
              </>
            )}
          </SettingsSection>
        </>
      )}
    </div>
  );
}

function JobRow({ job }: { job: QualityJob }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const canManage = useCanManageQuality();
  const canControl = canManage || job.created_by_id === user.id;
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: analysisKeys.queue });
    void queryClient.invalidateQueries({ queryKey: qualityKeys.jobs });
  };
  const act = useMutation({
    mutationFn: (action: "pause" | "resume" | "cancel") => qualityJobsApi[action](job.id),
    onSuccess: refresh,
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the job.")),
  });
  const what = labelOf(JOB_KIND_LABELS, job.kind);
  const files = Array.isArray(job.params.audio_file_ids) ? job.params.audio_file_ids.length : null;
  return (
    <li className="grid min-w-0 gap-2 rounded-lg border bg-background/40 px-3 py-2" data-testid="queue-job">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="text-sm font-medium">{what}</span>
        {files ? <span className="text-xs text-muted-foreground">{files.toLocaleString("en-US")} files</span> : null}
        <span className="text-xs text-muted-foreground" title={formatDateTime(job.created_at)}>
          started {formatRelativeTime(job.created_at)}
        </span>
        <div className="ml-auto flex gap-1">
          {!canControl ? null : job.state === "paused" ? (
            <Button variant="ghost" size="sm" onClick={() => act.mutate("resume")} disabled={act.isPending} aria-label={`Resume: ${what}`}>
              <Play aria-hidden /> Resume
            </Button>
          ) : job.state === "running" || job.state === "queued" || job.state === "waiting" ? (
            <Button variant="ghost" size="sm" onClick={() => act.mutate("pause")} disabled={act.isPending} aria-label={`Pause: ${what}`}>
              <Pause aria-hidden /> Pause
            </Button>
          ) : null}
          {canControl && (
            <Button variant="ghost" size="sm" onClick={() => act.mutate("cancel")} disabled={act.isPending} aria-label={`Cancel: ${what}`}>
              <X aria-hidden /> Cancel
            </Button>
          )}
        </div>
      </div>
      <p className="text-xs text-muted-foreground">{jobStatusText(job)}</p>
      {job.progress != null && <Progress value={Math.round(job.progress * 100)} aria-label={`${what} progress`} />}
    </li>
  );
}

function QueueRow({ item, ffmpeg }: { item: QueueItem; ffmpeg: boolean }) {
  const { analyze } = useAnalysisActions(item.track_id);
  return (
    <li className="grid min-w-0 gap-1 rounded-lg border bg-background/40 px-3 py-2" data-testid="queue-item">
      <div className="flex min-w-0 flex-wrap items-start gap-2">
        <ToneBadge tone={item.reason === "failed" ? "warning" : "neutral"}>{labelOf(QUEUE_REASON_LABELS, item.reason)}</ToneBadge>
        <div className="min-w-0 flex-1">
          <FileTitle file={item} />
        </div>
        <IntegrityBadge status={item.integrity_status} />
        {item.track_id && (
          <Button
            variant="outline"
            size="sm"
            disabled={!ffmpeg || analyze.isPending}
            onClick={() => analyze.mutate([item.audio_file_id])}
            aria-label={`Analyze now: ${item.title ?? "this file"}`}
          >
            Analyze now
          </Button>
        )}
      </div>
      {item.error && <p className="text-xs break-words text-muted-foreground">{item.error}</p>}
    </li>
  );
}
