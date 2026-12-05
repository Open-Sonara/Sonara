"use client";

/**
 * Sonara Quality (Phase 36), QU: one upgrade candidate as the Quality pages and the track section show it: where it
 * comes from, what it claims (labelled claimed: nothing is measured before a download), its tier against the current
 * file, whether it's the same recording and mastering, and why it's offered, held for review or not an upgrade.
 */
import Link from "next/link";
import type { ReactNode } from "react";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import type { User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { claimsSummary, masteringLabel, providerName, REVIEW_REASON_LABELS, SOURCE_LABELS, STATE_LABELS, type CandidateState, type UpgradeCandidate } from "@/lib/quality/upgrades";

const STATE_TONES: Record<CandidateState, Tone> = {
  found: "good",
  review: "warning",
  approved: "good",
  requested: "neutral",
  staged: "neutral",
  verified: "good",
  promoting: "neutral",
  promoted: "good",
  excluded: "neutral",
  rejected: "neutral",
  failed: "bad",
  expired: "neutral",
};

/** What a person may do with a candidate (the server checks the same). */
export function candidateActions(
  user: Pick<User, "permissions"> | null | undefined,
  candidate: Pick<UpgradeCandidate, "source" | "state" | "rejected_permanently" | "match"> & Partial<Pick<UpgradeCandidate, "awaiting_approval">>,
) {
  const open = candidate.state === "found" || candidate.state === "review";
  const manage = hasPermission(user, "quality.manage");
  const downloads = candidate.source === "provider" || candidate.source === "module";
  const mayDownload = !downloads || hasPermission(user, "acquisition.request");
  const sameRecording = candidate.match?.verdict !== "different";
  return {
    approve: open && manage && mayDownload && sameRecording && candidate.source !== "duplicate",
    keepBoth: candidate.state === "review" && manage && mayDownload && sameRecording,
    // a downloaded file waiting for approval is declined only by people who manage Quality (it cancels the upgrade)
    reject: open && (manage || !candidate.awaiting_approval),
    rejectForGood: (open || candidate.state === "rejected") && manage && !candidate.rejected_permanently,
    /** Why approving isn't offered, when it would otherwise be. */
    approveNote: !open || !sameRecording ? null : candidate.source === "duplicate" ? "This better copy is another track: merge the two in Duplicates." : !manage ? "Approving changes a shared file: people who manage Quality decide." : !mayDownload ? "Approving downloads a file: it needs permission to request acquisitions." : null,
  };
}

function tierText(candidate: UpgradeCandidate): string | null {
  const { improvement } = candidate;
  if (improvement.assessed === false) return improvement.reasons?.[0] ?? "Not compared with the quality profile yet.";
  const tier = improvement.tier;
  if (!tier) return null;
  const current = improvement.current_tier;
  return current ? `${tier.label} (${tier.kind}); the current file is ${current.label} (${current.kind})` : `${tier.label} (${tier.kind})`;
}

export function CandidateItem({ candidate, showTrack = false, actions, testId = "upgrade-candidate" }: { candidate: UpgradeCandidate; showTrack?: boolean; actions?: ReactNode; testId?: string }) {
  const claims = claimsSummary(candidate.claimed);
  const provider = providerName(candidate.provider);
  const tier = tierText(candidate);
  const why = candidate.reason ?? (candidate.state === "found" ? candidate.improvement.reasons?.[0] : null);
  const preference = candidate.improvement.mastering_preference;
  const trackTitle = candidate.track?.title;
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-card p-3" data-testid={testId} data-state={candidate.state}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <ToneBadge tone={STATE_TONES[candidate.state]}>{STATE_LABELS[candidate.state]}</ToneBadge>
        {candidate.review_reason && <ToneBadge tone="warning">{REVIEW_REASON_LABELS[candidate.review_reason]}</ToneBadge>}
        <span className="text-xs text-muted-foreground">
          {SOURCE_LABELS[candidate.source]}
          {provider && candidate.source !== "library" && candidate.source !== "inbox" ? ` · ${provider}` : ""}
        </span>
      </div>
      {showTrack && candidate.track ? (
        <p className="min-w-0 font-medium break-words">
          <Link href={`/tracks/${candidate.track.id}`} className="underline-offset-4 hover:underline">
            {trackTitle}
          </Link>
          {candidate.track.artist && <span className="text-muted-foreground"> · {candidate.track.artist}</span>}
        </p>
      ) : null}
      {candidate.title && candidate.title !== trackTitle && <p className="min-w-0 text-sm break-words">{candidate.title}</p>}
      <dl className="grid gap-1 text-sm sm:grid-cols-[auto_1fr] sm:gap-x-3">
        <dt className="text-muted-foreground">Claimed</dt>
        <dd className="min-w-0 break-words">{claims ? `${claims} (claimed, not measured)` : "Its quality isn’t known until it’s downloaded"}</dd>
        {tier && (
          <>
            <dt className="text-muted-foreground">Tier</dt>
            <dd className="min-w-0 break-words">{tier}</dd>
          </>
        )}
        <dt className="text-muted-foreground">Recording</dt>
        <dd className="min-w-0 break-words">
          {candidate.match.verdict === "different" ? "Another recording" : candidate.match.verdict === "review" ? "Possibly this recording" : "This recording"} · {masteringLabel(candidate.match)}
        </dd>
        {preference && preference.note !== why && (
          <>
            <dt className="text-muted-foreground">Preferred mastering</dt>
            <dd className="min-w-0 break-words">{preference.note}</dd>
          </>
        )}
      </dl>
      {why && <p className="text-sm text-muted-foreground">{why}</p>}
      {candidate.url && candidate.source === "provider" && (
        <p className="text-sm">
          <a href={candidate.url} target="_blank" rel="noopener noreferrer" className="underline underline-offset-4">
            The source
            <span className="sr-only"> (opens in a new tab)</span>
          </a>
        </p>
      )}
      {actions}
    </li>
  );
}
