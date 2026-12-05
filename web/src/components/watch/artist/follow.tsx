"use client";

/**
 * Sonara Watch (Phase 37), WE: following and monitoring state for this artist (follow, monitor, pause, resume, stop,
 * refresh now), the identity used (MusicBrainz or a provider), the last and next check, through `/watch/artists`.
 * Following and monitoring are independent: unfollowing keeps monitoring and stopping monitoring keeps the follow.
 * The monitoring settings themselves (mode, release types, acquisition) stay in the artist page's Monitor dialog.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, Radar, RefreshCw, UserCheck, UserPlus } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { STOP_PROMISE } from "@/components/collections/monitor-artist";
import { FOLLOWING_KEY } from "@/components/discovery/follow-button";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { monitoringKeys } from "@/lib/collections/monitoring";
import { formatRelativeTime } from "@/lib/utils/format";
import { watchKeys } from "@/lib/watch/api";
import { engineApi, engineKeys, type FollowView, followSummary } from "@/lib/watch/engine";
import type { WatchAccepted } from "@/lib/watch/types";
import type { ArtistWatchPart, ArtistWatchPartProps } from "./types";

function checks(row: FollowView): string | null {
  if (row.monitoring_state === "off") return null;
  const parts: string[] = [];
  parts.push(row.last_checked_at ? `Checked ${formatRelativeTime(row.last_checked_at)}` : "Not checked yet");
  if (row.next_check_at) parts.push(`next check ${formatRelativeTime(row.next_check_at)}`);
  if (row.musicbrainz_artist_id) parts.push("through MusicBrainz");
  else if (row.provider) parts.push(`through ${row.provider}`);
  return parts.join(" · ");
}

function FollowPart({ artistId, name }: ArtistWatchPartProps) {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const canListen = hasPermission(user, "library.stream");
  const canMonitor = hasPermission(user, "collections.use");
  const [stopping, setStopping] = useState(false);
  const query = useQuery({ queryKey: engineKeys.artist(artistId), queryFn: () => engineApi.artistRow(artistId), enabled: canListen });
  const changed = (row?: FollowView | null) => {
    if (row !== undefined) queryClient.setQueryData(engineKeys.artist(artistId), row);
    void queryClient.invalidateQueries({ queryKey: watchKeys.artists });
    void queryClient.invalidateQueries({ queryKey: FOLLOWING_KEY });
    void queryClient.invalidateQueries({ queryKey: monitoringKeys.artist(artistId) });
    void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
  };
  const run = useMutation({
    mutationFn: async (action: "follow" | "unfollow" | "monitor" | "stop" | "pause" | "resume"): Promise<FollowView | null> => {
      const row = query.data ?? null;
      if (action === "follow") return row ? engineApi.update(row.id, { followed: true }) : engineApi.follow({ artist_id: artistId });
      if (action === "monitor") return engineApi.follow({ artist_id: artistId, follow: false, monitor: {} });
      if (!row) return null;
      if (action === "unfollow") return engineApi.update(row.id, { followed: false });
      if (action === "stop") return engineApi.update(row.id, { monitoring: { mode: "disabled" } });
      return action === "pause" ? engineApi.pause(row.id) : engineApi.resume(row.id);
    },
    onSuccess: (row, action) => {
      // Both off: the row is gone, so the artist is neither followed nor monitored now.
      changed(row && !row.followed && row.monitoring_state === "off" ? null : row);
      const done: Record<typeof action, string> = {
        follow: `Following ${name}.`,
        unfollow: row && row.monitoring_state !== "off" ? `You no longer follow ${name}. Sonara keeps monitoring their releases.` : `You no longer follow ${name}.`,
        monitor: `Monitoring ${name}. Sonara checks the catalog for their releases.`,
        stop: `Stopped monitoring ${name}. Your music stays.`,
        pause: `Monitoring of ${name} is paused. Nothing is checked or removed until you resume.`,
        resume: `Monitoring ${name} again.`,
      };
      toast.success(done[action]);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change that.")),
  });
  const refresh = useMutation({
    mutationFn: (id: string) => engineApi.refresh(id),
    onSuccess: (answer: WatchAccepted) => {
      void queryClient.invalidateQueries({ queryKey: engineKeys.artist(artistId) });
      toast.success("refreshed_at" in answer ? `${name} was checked moments ago.` : `Checking ${name}’s releases soon, within the request budget.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t refresh.")),
  });

  if (!canListen) return <p className="text-sm text-muted-foreground">Following artists needs the permission to listen (library.stream).</p>;
  if (query.isPending) return <Skeleton className="h-16 w-full rounded-xl" />;
  if (query.isError) return <p className="text-sm text-muted-foreground">Couldn’t load whether you follow {name}: {errorMessage(query.error)}</p>;
  const row = query.data;
  const state = row?.monitoring_state ?? "off";
  const busy = run.isPending;
  const detail = row ? checks(row) : null;
  return (
    <div className="grid gap-3 rounded-xl border p-3" data-testid="artist-follow">
      <div className="grid gap-0.5 text-sm">
        <p className="font-medium" data-testid="artist-follow-state">
          {row ? followSummary(row) : "Not following · not monitored"}
        </p>
        {detail && <p className="text-muted-foreground">{detail}</p>}
        {state === "paused" && row?.monitoring_paused_reason === "cap" && <p className="text-muted-foreground">You monitor more artists than this server allows; monitoring resumes when there’s room.</p>}
        {!row?.followed && state !== "off" && <p className="text-muted-foreground">Monitored without following: it isn’t listed with the artists you follow.</p>}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" aria-pressed={Boolean(row?.followed)} disabled={busy} onClick={() => run.mutate(row?.followed ? "unfollow" : "follow")} data-testid="watch-follow">
          {row?.followed ? <UserCheck aria-hidden /> : <UserPlus aria-hidden />} {row?.followed ? "Unfollow" : "Follow"}
        </Button>
        {canMonitor && state === "off" && (
          <Button variant="outline" size="sm" disabled={busy} onClick={() => run.mutate("monitor")} data-testid="watch-monitor">
            <Radar aria-hidden /> Monitor
          </Button>
        )}
        {canMonitor && row && state === "active" && (
          <Button variant="outline" size="sm" disabled={busy} onClick={() => run.mutate("pause")} data-testid="watch-pause">
            <Pause aria-hidden /> Pause
          </Button>
        )}
        {canMonitor && row && state === "paused" && (
          <Button variant="outline" size="sm" disabled={busy} onClick={() => run.mutate("resume")} data-testid="watch-resume">
            <Play aria-hidden /> Resume
          </Button>
        )}
        {canMonitor && row && state !== "off" && (
          <Button variant="outline" size="sm" disabled={refresh.isPending || state === "paused"} onClick={() => refresh.mutate(row.id)} data-testid="watch-refresh">
            <RefreshCw aria-hidden /> {refresh.isPending ? "Asking…" : "Check now"}
          </Button>
        )}
        {canMonitor && row && state !== "off" && (
          <Button variant="ghost" size="sm" disabled={busy} onClick={() => setStopping(true)} data-testid="watch-stop">
            Stop monitoring
          </Button>
        )}
      </div>
      <ConfirmDialog open={stopping} onOpenChange={setStopping} title={`Stop monitoring ${name}?`} description={STOP_PROMISE} confirmLabel="Stop monitoring" onConfirm={() => run.mutateAsync("stop")} />
    </div>
  );
}

export const Follow: ArtistWatchPart = { available: true, heading: "Following", Component: FollowPart };
