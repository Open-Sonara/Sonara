/**
 * Sonara Watch (Phase 37), WR: the pieces every release view shares — the lifecycle badge, the date at its own
 * precision with how sure it is, and one release as a list row (linking to the release page, `/watch/releases/[id]`).
 */
import Link from "next/link";
import { ToneBadge } from "@/components/ui/tone-badge";
import { confidenceText, lifecycleText, lifecycleTone, releaseTypeText, releaseWhenText } from "@/lib/watch/release";
import type { DateConfidence, Lifecycle, ReleaseSummary } from "@/lib/watch/types";

export function LifecycleBadge({ lifecycle }: { lifecycle: Lifecycle }) {
  return (
    <ToneBadge tone={lifecycleTone(lifecycle)} className="shrink-0">
      {lifecycleText(lifecycle)}
    </ToneBadge>
  );
}

/** The date's confidence when it's worth saying: an official date, an unconfirmed one, or sources that disagree. */
export function ConfidenceBadge({ confidence }: { confidence: DateConfidence | null }) {
  if (!confidence || confidence === "catalog") return null;
  return (
    <ToneBadge tone={confidence === "conflicting" ? "warning" : confidence === "official" ? "good" : "neutral"} className="shrink-0">
      {confidenceText(confidence)}
    </ToneBadge>
  );
}

/** One release in a list: title (to its page), artist, type, its date in words, lifecycle and confidence. */
export function ReleaseRow({ release, showArtist = true }: { release: ReleaseSummary; showArtist?: boolean }) {
  const mine = [release.monitored ? "Monitored" : release.followed ? "Following" : null, release.owned ? "In your library" : null].filter(Boolean);
  return (
    <li className="grid gap-1.5 px-4 py-3 sm:flex sm:flex-wrap sm:items-center sm:justify-between" data-testid="watch-release-row">
      <div className="grid min-w-0 gap-0.5">
        <Link href={`/watch/releases/${release.release_group_id}`} className="truncate font-medium underline-offset-4 hover:underline focus-visible:underline">
          {release.title}
        </Link>
        <p className="text-xs text-muted-foreground">
          {showArtist && release.artist_name && (
            <>
              {release.artist_id ? (
                <Link href={`/artists/${release.artist_id}`} className="underline underline-offset-4">
                  {release.artist_name}
                </Link>
              ) : (
                release.artist_name
              )}
              {" · "}
            </>
          )}
          {releaseTypeText(release)}
          {mine.length > 0 && ` · ${mine.join(" · ")}`}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm tabular-nums" data-testid="watch-release-date">
          {releaseWhenText(release)}
        </span>
        <ConfidenceBadge confidence={release.date_confidence} />
        <LifecycleBadge lifecycle={release.lifecycle} />
      </div>
    </li>
  );
}
