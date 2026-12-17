"use client";

/**
 * Sonara Blend (Phase 42), W2: asking for a new playlist (`POST /blends/{id}/refresh`, need `generate`): the job on its
 * way with its step, the last failure with its hint (the last playlist stays), the server's cooldown after a playlist
 * ("you can ask again at …"), and why the playlist is out of date.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { jobActive, JobStatus } from "@/components/blend/shared/job-status";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { blendKeys } from "@/lib/blend/keys";
import { cooldownUntil, playlistApi, retryAt } from "@/lib/blend/playlist";
import type { BlendDetail, BlendJob } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { formatDateTime } from "@/lib/utils/format";
import { isClosed } from "../music/page-parts";
import { useFollowedJob } from "../music/use-job";

/** "Since this playlist was made: someone joined, new music. The next playlist takes it in." (null: up to date). */
export function outdatedText(outdated: readonly string[], label: (id: string) => string | null): string | null {
  const words = [...new Set(outdated.map((id) => label(id)).filter((w): w is string => Boolean(w)))];
  if (outdated.length === 0) return null;
  return words.length > 0 ? `Since this playlist was made: ${words.join(", ").toLowerCase()}. The next playlist takes it in.` : "Something changed since this playlist was made. The next playlist takes it in.";
}

export function PlaylistRefresh({ blend }: { blend: BlendDetail }) {
  const queryClient = useQueryClient();
  const options = useBlendOptions().data;
  const [started, setStarted] = useState<BlendJob | null>(null);
  const [tooSoon, setTooSoon] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const refreshAll = () => {
    for (const key of [blendKeys.detail(blend.id), blendKeys.tracks(blend.id), blendKeys.snapshots(blend.id), blendKeys.discoveries(blend.id), blendKeys.votes(blend.id)]) {
      void queryClient.invalidateQueries({ queryKey: key });
    }
  };
  const followed = useFollowedJob(blend.id, started, (job) => {
    refreshAll();
    if (job.status === "completed") toast.success("The new playlist is here.");
  });
  const refresh = useMutation({
    mutationFn: () => playlistApi.refresh(blend.id),
    onSuccess: ({ job }) => {
      setTooSoon(null);
      setStarted(job);
      void queryClient.invalidateQueries({ queryKey: blendKeys.detail(blend.id) });
    },
    onError: (error) => {
      const at = retryAt(error);
      setNow(Date.now());
      if (at) setTooSoon(at);
      else toast.error(errorMessage(error, "Couldn’t ask for a new playlist."));
    },
  });
  const job = followed && (jobActive(followed) || followed.status === "failed") ? followed : blend.job;
  const busy = jobActive(job) || refresh.isPending;
  const failed = blend.last_error;
  const minutes = options?.limits.manual_cooldown_minutes ?? 0;
  const soonest = cooldownUntil(blend.last_generated_at, minutes, Boolean(failed), new Date(now));
  const until = tooSoon && new Date(tooSoon).getTime() > now ? new Date(tooSoon) : soonest;
  const may = blend.access.generate && !isClosed(blend);
  // the button comes back by itself when the cooldown is over
  const untilMs = until?.getTime() ?? null;
  useEffect(() => {
    if (untilMs === null) return;
    const timer = setTimeout(() => setNow(Date.now()), Math.min(Math.max(0, untilMs - Date.now()) + 500, 2 ** 31 - 1));
    return () => clearTimeout(timer);
  }, [untilMs]);
  const outdated = outdatedText(blend.outdated, (id) => labelOf(options?.triggers, id));
  return (
    <div className="grid min-w-0 gap-3" data-testid="blend-playlist-refresh">
      <JobStatus job={job} hint={failed?.hint} onRetry={may && !busy ? () => refresh.mutate() : undefined} retrying={refresh.isPending} />
      {failed && !jobActive(job) && job?.status !== "failed" && (
        <Alert className="max-w-3xl" data-testid="blend-last-error">
          <AlertTriangle aria-hidden />
          <AlertTitle>{failed.message}</AlertTitle>
          <AlertDescription>
            {failed.hint} {blend.has_playlist ? "The last playlist is still here." : null} <span className="text-xs">({formatDateTime(failed.at)})</span>
          </AlertDescription>
        </Alert>
      )}
      {outdated && !busy && <p className="max-w-2xl text-sm text-muted-foreground text-pretty">{outdated}</p>}
      {may && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <Button variant="outline" size="sm" disabled={busy || Boolean(until)} onClick={() => refresh.mutate()} data-testid="blend-refresh" aria-describedby={until ? "blend-refresh-when" : undefined}>
            <RefreshCw aria-hidden className={busy ? "motion-safe:animate-spin" : undefined} />
            {failed ? "Try again" : blend.has_playlist ? "New playlist now" : "Make the first playlist"}
          </Button>
          {until && !busy && (
            <span id="blend-refresh-when" className="text-xs text-muted-foreground">
              You can ask for a new one from {formatDateTime(until.toISOString())}.
            </span>
          )}
        </div>
      )}
    </div>
  );
}
