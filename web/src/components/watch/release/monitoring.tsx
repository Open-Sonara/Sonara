"use client";

/**
 * Sonara Watch (Phase 37), WE: monitoring this release on its own, owned or not (monitor, pause, resume, check now,
 * stop; `/watch/releases/{id}/monitor`), whether an artist the person monitors already covers it, and the last and
 * next check. On the album page the release group comes from the album's monitoring (`/albums/{id}/monitoring`); the
 * album page's "Monitor release" dialog keeps the detailed settings (mode, edition, acquisition, profile).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, Radar, RefreshCw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { RELEASE_STOP_PROMISE } from "@/components/collections/monitor-release";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import type { UUID } from "@/lib/api/types";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { MODE_LABELS, monitoringApi, monitoringKeys } from "@/lib/collections/monitoring";
import { formatRelativeTime } from "@/lib/utils/format";
import { watchKeys } from "@/lib/watch/api";
import { engineApi, engineKeys, type ReleaseMonitoring } from "@/lib/watch/engine";
import type { WatchAccepted } from "@/lib/watch/types";
import type { ReleaseWatchPart, ReleaseWatchPartProps } from "./types";

type Action = "monitor" | "pause" | "resume" | "stop";

function stateLine(m: ReleaseMonitoring): string {
  if (m.monitored) {
    const mode = m.mode && m.mode !== "disabled" ? ` (${MODE_LABELS[m.mode]})` : "";
    return m.state === "paused" ? `Monitored on its own${mode} · paused` : `Monitored on its own${mode}`;
  }
  if (m.covered_by) return m.covered_by.paused ? `Covered by ${m.covered_by.name}, whose monitoring is paused` : `Covered by ${m.covered_by.name}, whom you monitor`;
  return "Not monitored";
}

function checkLine(m: ReleaseMonitoring): string | null {
  if (!m.monitored && !m.covered_by) return null;
  const parts = [m.last_checked_at ? `Checked ${formatRelativeTime(m.last_checked_at)}` : "Not checked yet"];
  if (m.next_check_at) parts.push(`next check ${formatRelativeTime(m.next_check_at)}`);
  return parts.join(" · ");
}

function ReleaseMonitoringBody({ groupId, title }: { groupId: UUID; title: string }) {
  const queryClient = useQueryClient();
  const [stopping, setStopping] = useState(false);
  const query = useQuery({ queryKey: engineKeys.release(groupId), queryFn: () => engineApi.release(groupId) });
  const changed = () => {
    void queryClient.invalidateQueries({ queryKey: engineKeys.release(groupId) });
    void queryClient.invalidateQueries({ queryKey: watchKeys.releases });
    void queryClient.invalidateQueries({ queryKey: monitoringKeys.all });
  };
  const run = useMutation({
    mutationFn: async (action: Action): Promise<unknown> => {
      if (action === "monitor") return engineApi.monitorRelease(groupId);
      if (action === "pause") return engineApi.pauseRelease(groupId);
      if (action === "resume") return engineApi.resumeRelease(groupId);
      return engineApi.unmonitorRelease(groupId);
    },
    onSuccess: (_, action) => {
      changed();
      const done: Record<Action, string> = {
        monitor: `Monitoring ${title}. Sonara checks the catalog for its editions.`,
        pause: `Monitoring of ${title} is paused. Nothing is checked or removed until you resume.`,
        resume: `Monitoring ${title} again.`,
        stop: `Stopped monitoring ${title}. Your music stays.`,
      };
      toast.success(done[action]);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change that.")),
  });
  const refresh = useMutation({
    mutationFn: () => engineApi.refreshRelease(groupId),
    onSuccess: (answer: WatchAccepted) => {
      void queryClient.invalidateQueries({ queryKey: engineKeys.release(groupId) });
      toast.success("refreshed_at" in answer ? `${title} was checked moments ago.` : `Checking ${title} soon, within the request budget.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t refresh.")),
  });

  if (query.isPending) return <Skeleton className="h-14 w-full rounded-xl" />;
  if (query.isError) return <p className="text-sm text-muted-foreground">Couldn’t load this release’s monitoring: {errorMessage(query.error)}</p>;
  const m = query.data;
  const active = m.monitored && m.state === "active";
  const paused = m.monitored && m.state === "paused";
  const full = !m.monitored && m.server.max_monitored_releases_per_user > 0 && m.server.monitored_releases >= m.server.max_monitored_releases_per_user;
  const checks = checkLine(m);
  return (
    <div className="grid gap-3 rounded-xl border p-3" data-testid="release-monitoring">
      <div className="grid gap-0.5 text-sm">
        <p className="font-medium" data-testid="release-monitoring-state">
          {stateLine(m)}
        </p>
        {checks && <p className="text-muted-foreground">{checks}</p>}
        {m.last_error && <p className="text-muted-foreground">The last check failed: {m.last_error}</p>}
        {!m.has_catalog_identity && <p className="text-muted-foreground">Sonara has no catalog identity for this release yet, so there’s nothing to check until it’s matched.</p>}
        {!m.server.monitoring_enabled && !m.monitored && <p className="text-muted-foreground">Monitoring is turned off on this server.</p>}
        {full && <p className="text-muted-foreground">You monitor {m.server.monitored_releases.toLocaleString("en-US")} releases, this server’s limit.</p>}
      </div>
      <div className="flex flex-wrap gap-2">
        {!m.monitored && (
          <Button variant="outline" size="sm" disabled={run.isPending || !m.server.monitoring_enabled || full} onClick={() => run.mutate("monitor")} data-testid="release-monitor">
            <Radar aria-hidden /> Monitor this release
          </Button>
        )}
        {active && (
          <Button variant="outline" size="sm" disabled={run.isPending} onClick={() => run.mutate("pause")} data-testid="release-pause">
            <Pause aria-hidden /> Pause
          </Button>
        )}
        {paused && (
          <Button variant="outline" size="sm" disabled={run.isPending} onClick={() => run.mutate("resume")} data-testid="release-resume">
            <Play aria-hidden /> Resume
          </Button>
        )}
        {active && m.has_catalog_identity && (
          <Button variant="outline" size="sm" disabled={refresh.isPending} onClick={() => refresh.mutate()} data-testid="release-refresh">
            <RefreshCw aria-hidden /> {refresh.isPending ? "Asking…" : "Check now"}
          </Button>
        )}
        {m.monitored && (
          <Button variant="ghost" size="sm" disabled={run.isPending} onClick={() => setStopping(true)} data-testid="release-stop">
            Stop monitoring
          </Button>
        )}
      </div>
      <ConfirmDialog open={stopping} onOpenChange={setStopping} title={`Stop monitoring ${title}?`} description={RELEASE_STOP_PROMISE} confirmLabel="Stop monitoring" onConfirm={() => run.mutateAsync("stop")} />
    </div>
  );
}

/** On the album page: the album's release group, from its monitoring. */
function AlbumMonitoring({ albumId, title }: { albumId: UUID; title: string }) {
  const album = useQuery({ queryKey: monitoringKeys.album(albumId), queryFn: () => monitoringApi.album(albumId), retry: false });
  if (album.isPending) return <Skeleton className="h-14 w-full rounded-xl" />;
  if (album.isError) return <p className="text-sm text-muted-foreground">Couldn’t load this album’s monitoring: {errorMessage(album.error)}</p>;
  if (album.data.release_group_id) return <ReleaseMonitoringBody groupId={album.data.release_group_id} title={title} />;
  return (
    <p className="text-sm text-muted-foreground" data-testid="release-monitoring">
      {album.data.monitored ? "Monitored from this album. " : ""}Sonara hasn’t matched this album to a catalog release yet, so it can only be monitored with “Monitor release” or through its artist.
    </p>
  );
}

function MonitoringPart({ releaseGroupId, albumId, title }: ReleaseWatchPartProps) {
  const allowed = hasPermission(useCurrentUser(), "collections.use");
  if (!allowed) return <p className="text-sm text-muted-foreground">Monitoring releases needs the Collections permission (collections.use).</p>;
  if (releaseGroupId) return <ReleaseMonitoringBody groupId={releaseGroupId} title={title} />;
  if (albumId) return <AlbumMonitoring albumId={albumId} title={title} />;
  return null;
}

export const Monitoring: ReleaseWatchPart = { available: true, heading: "Monitoring", Component: MonitoringPart };
