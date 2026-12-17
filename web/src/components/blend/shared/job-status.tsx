"use client";

/**
 * Sonara Blend (Phase 42): one job of a Blend (`BlendJob`) in words: queued, running with its step, waiting and for what,
 * failed with the server's message, its hint and a way to try again, stopped, or replaced by a newer request. "Stop" is
 * there where the server allows it (`can_cancel`: `POST /blends/{id}/jobs/{job}/cancel`). The words sit in a polite live
 * region that stays mounted, so changes of state are announced once each; the progress bar is only drawn (its percent is
 * never announced).
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Loader2, RotateCw } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { blendsApi } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendJob } from "@/lib/blend/types";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";

/** The steps jobs publish (`ctx.checkpoint(step=…)` on the server), in words. An unknown step says nothing. */
export const JOB_STEPS: Record<string, string> = {
  tastes: "Reading what everyone shares",
  profiles: "Waiting for taste profiles",
  profile: "Reading the listening and likes",
  extensions: "Asking the extensions",
  outside: "Asking music services outside the library",
  writing: "Saving the result",
  compatibility: "Comparing the tastes",
  analysis: "Finding what the tastes have in common",
  influence: "Looking at what people found through each other",
  reading: "Reading the plays from this Blend",
  listening: "Reading the listening history",
};

/** What a waiting job waits for (`waiting_for`), in words. */
export const JOB_WAITING: Record<string, string> = {
  slot: "Waiting for other Blend work on this server to finish.",
  retry: "Something went wrong. It tries again by itself.",
  profiles: "Waiting for taste profiles to be built.",
  people: "Waiting for the participants’ taste to be read.",
  history: "Waiting for an import of listening history to finish.",
  running_jobs: "Waiting for other work on this Blend to finish.",
};

/** The job's state in words: a title and the line under it (both plain text, for the live region too). */
export function jobWords(job: BlendJob, label = job.label): { title: string; detail: string | null; tone: "busy" | "failed" | "idle" } {
  const step = job.step ? (JOB_STEPS[job.step] ?? null) : null;
  const when = job.next_attempt_at ? formatDateTime(job.next_attempt_at) : null;
  switch (job.status) {
    case "queued":
      return { title: `${label}…`, detail: job.cancel_requested ? "Stopping…" : "Waiting to start.", tone: "busy" };
    case "running":
      return { title: `${label}…`, detail: job.cancel_requested ? "Stopping…" : step, tone: "busy" };
    case "waiting": {
      const why = (job.waiting_for && JOB_WAITING[job.waiting_for]) || "Waiting.";
      return { title: `${label}…`, detail: job.cancel_requested ? "Stopping…" : when ? `${why} Next try: ${when}.` : why, tone: "busy" };
    }
    case "failed":
      return { title: `${label}: it didn’t work`, detail: job.error, tone: "failed" };
    case "cancelled":
      return { title: `${label}: stopped`, detail: null, tone: "idle" };
    case "superseded":
      return { title: `${label}: a newer request took its place`, detail: null, tone: "idle" };
    default:
      return { title: `${label}: done`, detail: null, tone: "idle" };
  }
}

/** Whether the job is still on its way. */
export function jobActive(job: Pick<BlendJob, "status"> | null | undefined): boolean {
  return job?.status === "queued" || job?.status === "running" || job?.status === "waiting";
}

function percentOf(job: BlendJob): number | null {
  const value = job.progress?.percent;
  return typeof value === "number" && Number.isFinite(value) ? Math.min(100, Math.max(0, value)) : null;
}

export interface JobStatusProps {
  /** The job to show; nothing (an empty live region) without one. */
  job: BlendJob | null | undefined;
  /** What the job does, in words (default: the server's `label`, e.g. "Making a playlist"). */
  label?: string;
  /** What to do after a failure, in the server's words (e.g. `blend.last_error.hint`). */
  hint?: string | null;
  /** Try again after a failure (shown only then). */
  onRetry?: () => void;
  retrying?: boolean;
  /** Also show finished jobs (completed, stopped, replaced); default only active and failed ones. */
  showFinished?: boolean;
  onCancelled?: (job: BlendJob) => void;
  className?: string;
}

export function JobStatus({ job, label, hint, onRetry, retrying = false, showFinished = false, onCancelled, className }: JobStatusProps) {
  const queryClient = useQueryClient();
  const cancel = useMutation({
    mutationFn: (j: BlendJob) => blendsApi.cancelJob(j.blend_id as string, j.id),
    onSuccess: (updated) => {
      if (updated.blend_id) void queryClient.invalidateQueries({ queryKey: blendKeys.one(updated.blend_id) });
      onCancelled?.(updated);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t stop it.")),
  });
  const shown = job && (jobActive(job) || job.status === "failed" || showFinished) ? job : null;
  const words = shown ? jobWords(shown, label ?? shown.label) : null;
  const percent = shown && shown.status === "running" ? percentOf(shown) : null;
  const canCancel = Boolean(shown && shown.can_cancel && !shown.cancel_requested && shown.blend_id && jobActive(shown));
  return (
    <div className={cn("grid min-w-0 gap-2", !shown && "contents", className)} data-testid="blend-job-status" data-status={shown?.status}>
      <div role="status" aria-live="polite" className={cn(!shown && "sr-only")}>
        {words && (
          <div className="flex min-w-0 items-start gap-2 text-sm">
            {words.tone === "busy" ? (
              <Loader2 className="mt-0.5 size-4 shrink-0 text-muted-foreground motion-safe:animate-spin" aria-hidden />
            ) : words.tone === "failed" ? (
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
            ) : null}
            <div className="grid min-w-0 gap-0.5">
              <p className={cn("font-medium text-pretty", words.tone !== "failed" && "text-muted-foreground")}>{words.title}</p>
              {words.detail && <p className="text-muted-foreground text-pretty">{words.detail}</p>}
              {shown?.status === "failed" && hint && <p className="text-muted-foreground text-pretty">{hint}</p>}
            </div>
          </div>
        )}
      </div>
      {percent !== null && (
        <div aria-hidden className="h-1.5 w-full max-w-sm overflow-hidden rounded-full bg-chart/15" data-testid="blend-job-progress">
          <div className="h-full rounded-e-[4px] bg-chart motion-safe:transition-[width]" style={{ width: `${percent}%` }} />
        </div>
      )}
      {shown && (canCancel || (shown.status === "failed" && onRetry)) && (
        <div className="flex flex-wrap gap-2">
          {shown.status === "failed" && onRetry && (
            <Button variant="outline" size="sm" onClick={onRetry} disabled={retrying}>
              <RotateCw aria-hidden /> {retrying ? "Trying again…" : "Try again"}
            </Button>
          )}
          {canCancel && (
            <Button variant="outline" size="sm" onClick={() => cancel.mutate(shown)} disabled={cancel.isPending} aria-label={`Stop: ${label ?? shown.label}`}>
              Stop
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
