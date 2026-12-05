"use client";

/**
 * Sonara Quality (Phase 36), QU: what a person can do with a candidate — approve it (the upgrade pipeline starts),
 * keep both files (from the review queue), reject it once, or reject it for good (never offered again). Buttons
 * appear only for what the person may do; the server checks the same permissions.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, Copy, X } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { qualityKeys } from "@/lib/quality/api";
import { upgradesApi, type UpgradeCandidate } from "@/lib/quality/upgrades";
import { candidateActions } from "./candidate-item";

type Action = "approve" | "keep_both" | "reject" | "reject_permanently";

const DONE: Record<Action, string> = {
  approve: "Approved: the upgrade starts",
  keep_both: "Keeping both files",
  reject: "Rejected",
  reject_permanently: "Rejected for good",
};

/** Refresh what a decision on a candidate changes. */
export function useRefreshCandidates() {
  const queryClient = useQueryClient();
  return (trackId?: string) => {
    for (const key of [qualityKeys.candidates, qualityKeys.reviews, qualityKeys.overview, ...(trackId ? [qualityKeys.track(trackId)] : [])]) void queryClient.invalidateQueries({ queryKey: [...key] });
  };
}

export function CandidateActions({ candidate, review = false }: { candidate: UpgradeCandidate; review?: boolean }) {
  const user = useCurrentUser();
  const can = candidateActions(user, candidate);
  const refresh = useRefreshCandidates();
  const [confirmForGood, setConfirmForGood] = useState(false);
  const act = useMutation({
    mutationFn: async (action: Action) => {
      if (review) return upgradesApi.decide(candidate.id, { decision: action });
      if (action === "approve") return upgradesApi.approve(candidate.id);
      return upgradesApi.reject(candidate.id, { permanently: action === "reject_permanently" });
    },
    onSuccess: (_, action) => {
      toast.success(DONE[action]);
      refresh(candidate.track_id);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t do that.")),
  });
  if (!can.approve && !can.keepBoth && !can.reject && !can.rejectForGood) return null;
  const busy = act.isPending;
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {can.approve && (
        <Button size="sm" variant="outline" disabled={busy} onClick={() => act.mutate("approve")}>
          <Check aria-hidden /> Approve upgrade
        </Button>
      )}
      {review && can.keepBoth && (
        <Button size="sm" variant="outline" disabled={busy} onClick={() => act.mutate("keep_both")}>
          <Copy aria-hidden /> Keep both
        </Button>
      )}
      {can.reject && (
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => act.mutate("reject")}>
          <X aria-hidden /> Reject
        </Button>
      )}
      {can.rejectForGood && (
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => setConfirmForGood(true)}>
          Reject for good
        </Button>
      )}
      {can.approveNote && <span className="text-xs text-muted-foreground">{can.approveNote}</span>}
      <ConfirmDialog
        open={confirmForGood}
        onOpenChange={setConfirmForGood}
        title="Reject this candidate for good?"
        description="Sonara won’t offer this source for the recording again, for anyone. Rejecting it once instead lets it come back if what it offers changes."
        confirmLabel="Reject for good"
        destructive
        onConfirm={() => act.mutateAsync("reject_permanently")}
      />
    </div>
  );
}
