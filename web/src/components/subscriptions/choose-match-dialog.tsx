"use client";

import Link from "next/link";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Download, ExternalLink } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { ScoreBadge } from "@/components/imports/import-badges";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { subscriptionsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { FoundCandidate, SubscriptionEntry } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { CANDIDATE_VERDICT_LABELS, candidateExplanation, candidateMeta, candidateVerdict } from "@/lib/imports/find";
import type { MatchThresholds } from "@/lib/imports/match-explain";
import { cn } from "@/lib/utils";
import { formatDuration } from "@/lib/utils/format";

type Problem = { message: string; notAuthorized: boolean };

const VERDICT_STYLE = {
  confident: "text-success",
  possible: "text-warning",
  none: "text-muted-foreground",
} as const;

function CandidateRow({
  candidate,
  entry,
  thresholds,
  sourceLabel,
  busy,
  pending,
  onChoose,
}: {
  candidate: FoundCandidate;
  entry: SubscriptionEntry;
  thresholds: MatchThresholds;
  sourceLabel: string;
  busy: boolean;
  pending: boolean;
  onChoose: () => void;
}) {
  const verdict = candidateVerdict(candidate.score, thresholds);
  const explanation = candidateExplanation(candidate.factors, { hasAlbum: Boolean(entry.album), hasDuration: Boolean(entry.duration_ms) });
  return (
    <li className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border bg-background/40 p-3" data-testid="match-candidate">
      <div className="grid min-w-0 flex-1 basis-52 gap-0.5">
        <a
          href={candidate.url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex max-w-full items-center gap-1 rounded-sm text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          <span className="truncate">{candidate.title}</span>
          <ExternalLink className="size-3 shrink-0 text-muted-foreground" aria-hidden />
        </a>
        <p className="truncate text-xs text-muted-foreground">{candidateMeta(candidate, entry.duration_ms, sourceLabel)}</p>
        <p className="text-xs">
          <span className={cn("font-medium", VERDICT_STYLE[verdict])}>{CANDIDATE_VERDICT_LABELS[verdict]}</span>
          {explanation && <span className="text-muted-foreground"> · {explanation}</span>}
        </p>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <ScoreBadge score={candidate.score} factors={candidate.factors} entry={{ album: entry.album ?? null, duration_ms: entry.duration_ms }} thresholds={thresholds} label={`${candidate.title} on YouTube`} />
        <Button size="sm" variant={verdict === "none" ? "outline" : "default"} disabled={busy} onClick={onChoose} aria-label={`Download “${candidate.title}” for ${entry.title}`}>
          <Download aria-hidden /> {pending ? "Starting…" : "Download"}
        </Button>
      </div>
    </li>
  );
}

/** Pick one of the YouTube candidates found for a subscription item and download it. */
export function ChooseMatchDialog({
  subscriptionId,
  entry,
  sourceLabel,
  thresholds,
  open,
  onOpenChange,
}: {
  subscriptionId: string;
  entry: SubscriptionEntry;
  /** Where the item's reference length comes from, e.g. "Spotify". */
  sourceLabel: string;
  thresholds: MatchThresholds;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const canManageSources = hasPermission(user, "acquisition.manage");
  const [problem, setProblem] = useState<Problem | null>(null);
  const candidates = [...(entry.found_candidates ?? [])].sort((a, b) => (b.score ?? -1) - (a.score ?? -1));

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptionEntriesAll(subscriptionId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.subscription(subscriptionId) });
  };

  const acquire = useMutation({
    mutationFn: (url: string) => subscriptionsApi.acquireEntry(subscriptionId, entry.id, url),
    onSuccess: (updated) => {
      refresh();
      void queryClient.invalidateQueries({ queryKey: queryKeys.downloads });
      toast.success(
        updated.status === "awaiting_approval" ? `“${entry.title}” is waiting for approval` : `Downloading “${entry.title}”`,
      );
      onOpenChange(false);
    },
    onError: (error) => {
      if (isApiError(error) && error.status === 403 && error.details?.reason === "not_authorized") {
        setProblem({ message: error.message || "That video isn’t from an authorized source.", notAuthorized: true });
      } else if (isApiError(error) && error.status === 409) {
        setProblem({ message: error.message || "This item is already in your library or downloading.", notAuthorized: false });
        refresh();
      } else {
        setProblem({ message: errorMessage(error, "Couldn’t start the download."), notAuthorized: false });
      }
    },
  });

  const details = [entry.artists.join(", ") || "Unknown artist", entry.album, entry.duration_ms ? formatDuration(entry.duration_ms / 1000) : null]
    .filter(Boolean)
    .join(" · ");

  return (
    <Dialog open={open} onOpenChange={(next) => !acquire.isPending && onOpenChange(next)}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Choose a match</DialogTitle>
          <DialogDescription>
            For <span className="font-medium text-foreground">{entry.title}</span> · {details}. Pick the YouTube video to download; the score shows how
            closely it matches (tap it for details).
          </DialogDescription>
        </DialogHeader>
        {entry.message && <p className="text-sm text-muted-foreground">{entry.message}</p>}
        {problem && (
          <FormAlert>
            {problem.message}
            {problem.notAuthorized &&
              (canManageSources ? (
                <>
                  {" "}
                  <Link href="/settings/acquisition" className="font-medium underline underline-offset-4" onClick={() => onOpenChange(false)}>
                    Authorize sources in Settings → Acquisition
                  </Link>
                  , for example the channel or the provider-wide YouTube grant.
                </>
              ) : (
                " Ask an administrator to authorize the channel (or YouTube as a whole) in Settings → Acquisition."
              ))}
          </FormAlert>
        )}
        {candidates.length === 0 ? (
          <p className="text-sm text-muted-foreground">No YouTube candidates were found for this item.</p>
        ) : (
          <ul className="grid gap-2" aria-label="YouTube candidates">
            {candidates.map((candidate) => (
              <CandidateRow
                key={candidate.url}
                candidate={candidate}
                entry={entry}
                thresholds={thresholds}
                sourceLabel={sourceLabel}
                busy={acquire.isPending}
                pending={acquire.isPending && acquire.variables === candidate.url}
                onChoose={() => {
                  setProblem(null);
                  acquire.mutate(candidate.url);
                }}
              />
            ))}
          </ul>
        )}
        <p className="text-xs text-muted-foreground">Downloads follow the authorized-source rules and may need approval, depending on your server’s settings.</p>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={acquire.isPending}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
