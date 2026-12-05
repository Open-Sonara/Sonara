"use client";

/**
 * Sonara Quality (Phase 36), QU: alternatives and upgrade candidates (claimed qualities labelled claimed), mastering
 * information and upgrade monitoring status; actions Search for upgrade, Reject candidate, Enable/Disable monitoring
 * and Pin mastering. Owned by QU.
 */
import { useMutation, useQuery } from "@tanstack/react-query";
import { Eye, EyeOff, Pin, PinOff, Search } from "lucide-react";
import { toast } from "sonner";
import { CandidateActions, useRefreshCandidates } from "@/components/quality/upgrades/candidate-actions";
import { CandidateItem } from "@/components/quality/upgrades/candidate-item";
import { useSearchNow } from "@/components/quality/upgrades/watchlist";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { canDisableMonitoring, isOpen, MONITORING_LABELS, stoppedLabel, upgradeKeys, upgradesApi, WATCH_REASON_LABELS, type Monitoring, type TrackUpgrades } from "@/lib/quality/upgrades";
import { formatDateTime } from "@/lib/utils/format";
import type { QualityPart, QualityPartProps } from "./types";

function pinnedText(pinned: string | null): string {
  if (!pinned) return "No mastering pinned: upgrades must match the current file’s mastering.";
  if (pinned.startsWith("edition:")) return "A release edition’s mastering is pinned: a person confirms each upgrade.";
  return "A file’s mastering is pinned: upgrades must match it.";
}

function Monitor({ trackId, state }: { trackId: string; state: TrackUpgrades }) {
  const user = useCurrentUser();
  const refresh = useRefreshCandidates();
  const search = useSearchNow();
  const manage = hasPermission(user, "quality.manage");
  const change = useMutation({
    mutationFn: async (mode: Monitoring): Promise<void> => {
      if (mode === "off") await upgradesApi.unmonitor(trackId);
      else await upgradesApi.monitor(trackId, mode);
    },
    onSuccess: (_, mode) => {
      toast.success(mode === "off" ? "Monitoring turned off" : "Monitoring turned on");
      refresh(trackId);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change monitoring.")),
  });
  const pin = useMutation({
    mutationFn: (mastering: string | null) => upgradesApi.pinMastering(trackId, mastering),
    onSuccess: (_, mastering) => {
      toast.success(mastering ? "Mastering pinned" : "Mastering unpinned");
      refresh(trackId);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t pin the mastering.")),
  });
  const entry = state.watch;
  const busy = change.isPending || pin.isPending || search.isPending;
  if (state.accepted_permanently) {
    return <p className="text-sm text-muted-foreground">The current file was accepted permanently, so Sonara doesn’t look for a better one.</p>;
  }
  return (
    <div className="grid gap-2" data-testid="track-upgrade-monitoring">
      <p className="text-sm">
        {MONITORING_LABELS[state.monitoring]}
        {entry && ` · ${WATCH_REASON_LABELS[entry.reason]}`}
        {entry?.next_search_at && ` · next search ${formatDateTime(entry.next_search_at)}`}
      </p>
      {entry?.request_only && <p className="text-sm text-muted-foreground">A request: Sonara searches and lists what it finds, and someone who may download decides.</p>}
      {!entry && state.monitoring === "off" && <p className="text-sm text-muted-foreground">Not on the watchlist.</p>}
      {entry?.stopped_reason && <p className="text-sm text-muted-foreground">{stoppedLabel(entry.stopped_reason)}</p>}
      <p className="text-sm text-muted-foreground">{pinnedText(state.pinned_mastering)}</p>
      <div className="flex flex-wrap gap-1.5">
        <Button size="sm" variant="outline" disabled={busy} onClick={() => search.mutate(trackId)}>
          <Search aria-hidden /> Search for upgrade
        </Button>
        {state.monitoring === "off" ? (
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => change.mutate("manual")}>
            <Eye aria-hidden /> Enable monitoring
          </Button>
        ) : (
          canDisableMonitoring(user, state) && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => change.mutate("off")}>
              <EyeOff aria-hidden /> Disable monitoring
            </Button>
          )
        )}
        {manage && state.monitoring !== "auto" && (
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => change.mutate("auto")}>
            Allow automatic upgrades
          </Button>
        )}
        {manage &&
          (state.pinned_mastering ? (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => pin.mutate(null)}>
              <PinOff aria-hidden /> Unpin mastering
            </Button>
          ) : (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => pin.mutate("current")}>
              <Pin aria-hidden /> Pin current mastering
            </Button>
          ))}
      </div>
      {state.monitoring !== "off" && !canDisableMonitoring(user, state) && (
        <p className="text-xs text-muted-foreground">
          {state.monitoring === "auto" ? "Automatic upgrades were allowed by someone who manages Quality" : "Someone else asked Sonara to watch this recording"}, so only people who manage Quality can turn monitoring off.
        </p>
      )}
      {state.monitoring === "auto" && <p className="text-xs text-muted-foreground">Automatic upgrades happen only while an administrator allows them in Quality settings, within the automatic-download limits, and never for another mastering.</p>}
    </div>
  );
}

function UpgradesPart({ trackId }: QualityPartProps) {
  const state = useQuery({ queryKey: upgradeKeys.track(trackId), queryFn: () => upgradesApi.track(trackId) });
  const list = useQuery({ queryKey: upgradeKeys.trackCandidates(trackId), queryFn: () => upgradesApi.trackCandidates(trackId, { open_only: false, limit: 50 }) });
  if (state.isPending || list.isPending) return <ListSkeleton rows={2} />;
  if (state.isError) return <ErrorState error={state.error} title="Couldn’t load upgrade monitoring" onRetry={() => void state.refetch()} />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load the upgrade candidates" onRetry={() => void list.refetch()} />;
  const items = list.data.items;
  const open = items.filter(isOpen);
  const other = items.filter((c) => !isOpen(c));
  return (
    <div className="grid gap-3" data-testid="track-upgrades">
      <Monitor trackId={trackId} state={state.data} />
      {open.length > 0 ? (
        <ul className="grid gap-2" aria-label="Upgrade candidates">
          {open.map((c) => (
            <CandidateItem key={c.id} candidate={c} actions={<CandidateActions candidate={c} review={c.state === "review"} />} />
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">No better file found{items.length ? " that’s an upgrade" : " yet"}.</p>
      )}
      {other.length > 0 && (
        <details className="grid gap-2">
          <summary className="cursor-pointer text-sm text-muted-foreground">
            {other.length} other {other.length === 1 ? "candidate" : "candidates"} (set aside, rejected or done)
          </summary>
          <ul className="mt-2 grid gap-2" aria-label="Other candidates">
            {other.map((c) => (
              <CandidateItem key={c.id} candidate={c} />
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

export const Upgrades: QualityPart = { available: true, heading: "Upgrades", Component: UpgradesPart };
