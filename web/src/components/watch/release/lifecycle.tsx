"use client";

/**
 * Sonara Watch (Phase 37), WR: the release's lifecycle (announced, scheduled, released, delayed, cancelled…), its date
 * at its real precision with the confidence and time zone, which tracks are out (a pre-released single counts before
 * album day), editions, regional availability, what each source says, and the date history and catalog changes
 * (`/watch/releases/{id}`). On the album page only the album is known: the release group is found through
 * `GET /watch/releases?album_id=`.
 */
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { ToneBadge } from "@/components/ui/tone-badge";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ConfidenceBadge, LifecycleBadge } from "@/components/watch/releases/release-bits";
import { formatDate, formatRelativeTime } from "@/lib/utils/format";
import {
  changeText,
  completionText,
  dateChangeText,
  isUpcoming,
  precisionText,
  providerName,
  regionName,
  regionText,
  releaseDateText,
  releaseKeys,
  releaseTypeText,
  releaseWhenText,
  TRACK_STATE_LABELS,
  trackStateTone,
  watchReleaseApi,
  type ReleaseDetail,
} from "@/lib/watch/release";
import type { ReleaseWatchPart, ReleaseWatchPartProps } from "./types";

function LifecyclePart({ releaseGroupId, albumId, surface }: ReleaseWatchPartProps) {
  const byAlbum = !releaseGroupId && !!albumId;
  const lookup = useQuery({
    queryKey: releaseKeys.forAlbum(albumId ?? ""),
    queryFn: () => watchReleaseApi.forAlbum(albumId as string),
    enabled: byAlbum,
  });
  const groupId = releaseGroupId ?? lookup.data?.items[0]?.release_group_id ?? null;
  const detail = useQuery({
    queryKey: releaseKeys.detail(groupId ?? ""),
    queryFn: () => watchReleaseApi.detail(groupId as string),
    enabled: !!groupId,
  });

  if (byAlbum && lookup.isPending) return <ListSkeleton rows={2} />;
  if (byAlbum && lookup.isError) return <ErrorState error={lookup.error} onRetry={() => void lookup.refetch()} />;
  if (!groupId) {
    return (
      <p className="text-sm text-muted-foreground" data-testid="release-lifecycle-unlinked">
        This album isn’t linked to a release in the catalog yet. It is once its artist’s discography is checked.
      </p>
    );
  }
  if (detail.isPending) return <ListSkeleton rows={2} />;
  if (detail.isError) return <ErrorState error={detail.error} onRetry={() => void detail.refetch()} />;
  const others = byAlbum ? (lookup.data?.items.slice(1) ?? []) : [];
  return <ReleaseLifecycle detail={detail.data} surface={surface} others={others.map((o) => ({ id: o.release_group_id, title: o.title }))} />;
}

export function ReleaseLifecycle({ detail, surface, others = [] }: { detail: ReleaseDetail; surface: "album" | "release"; others?: { id: string; title: string }[] }) {
  const { summary } = detail;
  const upcoming = isUpcoming(summary.lifecycle);
  const outEarly = detail.tracks.filter((t) => t.state !== "upcoming" && t.available_since).length;
  const showTracks = detail.tracks.length > 0 && (surface === "release" || detail.tracks.some((t) => t.state === "upcoming"));
  return (
    <div className="grid min-w-0 gap-3 rounded-lg border p-4" data-testid="release-lifecycle">
      <div className="flex flex-wrap items-center gap-2">
        <LifecycleBadge lifecycle={summary.lifecycle} />
        <span className="font-medium" data-testid="release-lifecycle-date">
          {releaseWhenText(summary)}
        </span>
        <ConfidenceBadge confidence={summary.date_confidence} />
        {summary.date && summary.date_precision !== "day" && <span className="text-xs text-muted-foreground">{precisionText(summary.date_precision)}</span>}
      </div>
      <p className="text-xs text-muted-foreground">
        {releaseTypeText(summary)}
        {summary.release_timezone ? ` · Release day in ${summary.release_timezone}` : upcoming && summary.date_precision === "day" ? " · Release day counted in UTC" : ""}
        {summary.checked_at && ` · Checked ${formatRelativeTime(summary.checked_at)}`}
        {surface === "album" && (
          <>
            {" · "}
            <Link href={`/watch/releases/${summary.release_group_id}`} className="underline underline-offset-4">
              Release page
            </Link>
          </>
        )}
      </p>
      {summary.date_confidence === "conflicting" && (
        <p className="text-sm text-muted-foreground">Sources give different dates; the date shown is the most trusted source’s. Each source’s date is below.</p>
      )}
      {detail.completion && (
        <p className="text-sm" data-testid="release-lifecycle-completion">
          {completionText(detail.completion)}
          {outEarly > 0 && upcoming && ` · ${outEarly === 1 ? "1 track is" : `${outEarly} tracks are`} out ahead of the release`}
        </p>
      )}
      {others.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Also an edition of{" "}
          {others.map((o, i) => (
            <span key={o.id}>
              {i > 0 && ", "}
              <Link href={`/watch/releases/${o.id}`} className="underline underline-offset-4">
                {o.title}
              </Link>
            </span>
          ))}
        </p>
      )}
      {showTracks && <Tracks detail={detail} open={surface === "release" && detail.tracks.length <= 30} />}
      <Regions detail={detail} />
      {surface === "release" && <Editions detail={detail} />}
      <Sources detail={detail} />
      <History detail={detail} />
    </div>
  );
}

function Tracks({ detail, open }: { detail: ReleaseDetail; open: boolean }) {
  return (
    <details className="text-sm" open={open} data-testid="release-lifecycle-tracks">
      <summary className="cursor-pointer text-xs font-medium text-muted-foreground">Tracks</summary>
      <ol className="mt-2 grid gap-1">
        {detail.tracks.map((t) => (
          <li key={`${t.disc}-${t.position}`} className="flex flex-wrap items-center justify-between gap-2">
            <span className="min-w-0 truncate">
              <span className="tabular-nums text-muted-foreground">{t.position}. </span>
              {t.title}
            </span>
            <span className="flex items-center gap-2 text-xs text-muted-foreground">
              {t.available_since && <span>Out since {releaseDateText(t.available_since)}</span>}
              <ToneBadge tone={trackStateTone(t.state)}>{TRACK_STATE_LABELS[t.state]}</ToneBadge>
            </span>
          </li>
        ))}
      </ol>
    </details>
  );
}

function Regions({ detail }: { detail: ReleaseDetail }) {
  if (!detail.regions || detail.regions.length === 0) {
    return <p className="text-xs text-muted-foreground">Regional availability: unknown (no source has said where it’s out).</p>;
  }
  return (
    <details className="text-sm" data-testid="release-lifecycle-regions">
      <summary className="cursor-pointer text-xs font-medium text-muted-foreground">Regional availability</summary>
      <ul className="mt-2 grid gap-1">
        {detail.regions.map((r) => (
          <li key={r.region} className="flex flex-wrap items-center justify-between gap-2">
            <span>
              {regionName(r.region)}
              {r.preferred && <span className="text-xs text-muted-foreground"> · your region</span>}
            </span>
            <span className="text-xs text-muted-foreground">
              {regionText(r)} · {r.providers.map(providerName).join(", ")}
            </span>
          </li>
        ))}
      </ul>
    </details>
  );
}

function Editions({ detail }: { detail: ReleaseDetail }) {
  if (detail.editions.length === 0) return null;
  return (
    <details className="text-sm" data-testid="release-lifecycle-editions">
      <summary className="cursor-pointer text-xs font-medium text-muted-foreground">Editions ({detail.editions.length})</summary>
      <ul className="mt-2 grid gap-1.5">
        {detail.editions.map((e) => (
          <li key={e.id} className="grid gap-0.5">
            <span>
              {e.album_id ? (
                <Link href={`/albums/${e.album_id}`} className="underline underline-offset-4">
                  {e.title}
                </Link>
              ) : (
                e.title
              )}
            </span>
            <span className="text-xs text-muted-foreground">
              {[
                releaseDateText(e.date),
                e.format,
                e.country ? regionName(e.country) : null,
                e.label,
                e.catalog_number,
                e.track_count != null ? `${e.track_count} ${e.track_count === 1 ? "track" : "tracks"}` : null,
                e.status && e.status !== "official" ? e.status : null,
                e.providers.map(providerName).join(", "),
              ]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </li>
        ))}
      </ul>
    </details>
  );
}

const SOURCE_STATES: Record<string, string> = { not_found: "no longer listed", error: "couldn’t be checked", pending: "not checked yet" };

function Sources({ detail }: { detail: ReleaseDetail }) {
  // one row per provider: its release group, else its first album (a provider without groups, like Deezer)
  const byProvider = new Map<string, ReleaseDetail["sources"][number]>();
  for (const s of detail.sources) {
    const seen = byProvider.get(s.provider);
    if (!seen || (seen.kind !== "release_group" && s.kind === "release_group")) byProvider.set(s.provider, s);
  }
  const groups = [...byProvider.values()];
  if (groups.length === 0) return null;
  return (
    <details className="text-sm" data-testid="release-lifecycle-sources">
      <summary className="cursor-pointer text-xs font-medium text-muted-foreground">What each source says</summary>
      <ul className="mt-2 grid gap-1">
        {groups.map((s) => (
          <li key={`${s.provider}-${s.external_id}`} className="flex flex-wrap items-center justify-between gap-2">
            <span>{providerName(s.provider)}</span>
            <span className="text-xs text-muted-foreground">
              {releaseDateText(s.date)}
              {SOURCE_STATES[s.state] && ` · ${SOURCE_STATES[s.state]}`}
              {s.checked_at && ` · checked ${formatRelativeTime(s.checked_at)}`}
            </span>
          </li>
        ))}
      </ul>
    </details>
  );
}

function History({ detail }: { detail: ReleaseDetail }) {
  if (detail.date_history.length === 0 && detail.changes.length === 0) return null;
  return (
    <details className="text-sm" data-testid="release-lifecycle-history">
      <summary className="cursor-pointer text-xs font-medium text-muted-foreground">History</summary>
      {detail.date_history.length > 0 && (
        <ul className="mt-2 grid gap-1" aria-label="Date changes">
          {detail.date_history.map((d, i) => (
            <li key={`${d.observed_at}-${i}`} className="flex flex-wrap justify-between gap-2">
              <span>{dateChangeText(d)}</span>
              <span className="text-xs text-muted-foreground">{formatDate(d.observed_at)}</span>
            </li>
          ))}
        </ul>
      )}
      {detail.changes.length > 0 && (
        <ul className="mt-2 grid gap-1" aria-label="Catalog changes">
          {detail.changes.map((c) => (
            <li key={c.id} className="flex flex-wrap justify-between gap-2">
              <span>{changeText(c)}</span>
              <span className="text-xs text-muted-foreground">{formatDate(c.observed_at)}</span>
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

export const Lifecycle: ReleaseWatchPart = { available: true, heading: "Release status", Component: LifecyclePart };
