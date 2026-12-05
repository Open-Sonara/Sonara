"use client";

/**
 * Sonara Watch (Phase 37), WX: this artist's monitoring settings on the artist page: whether you follow and monitor
 * them (independently), the monitoring profile, the effective policy with where each value comes from (WP's
 * resolution when installed, else Collections'), and the last successful catalog check. Changes are made with the
 * panel's follow and monitor controls and on Monitored artists. Needs collections.use (monitoring does).
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { CatalogNotice, PolicyList } from "@/components/watch/center/shared";
import { ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { centerApi, centerKeys, type MonitoredArtistView } from "@/lib/watch/center";
import { formatRelativeTime } from "@/lib/utils/format";
import type { ArtistWatchPart, ArtistWatchPartProps } from "./types";

/** The four follow/monitor combinations in words. */
export function followStateText(row: Pick<MonitoredArtistView, "followed" | "state"> | null, name: string): string {
  if (!row || (!row.followed && row.state === "off")) return `You don’t follow or monitor ${name}. Monitoring settings apply once you monitor them.`;
  if (row.state === "off") return `You follow ${name} without monitoring, so no monitoring settings apply. Their new releases show in Watch.`;
  const paused = row.state === "paused" ? " Monitoring is paused: nothing is checked until you resume." : "";
  return row.followed ? `You follow and monitor ${name}.${paused}` : `You monitor ${name} without following them.${paused}`;
}

function PolicyPart({ artistId, name }: ArtistWatchPartProps) {
  const query = useQuery({ queryKey: centerKeys.artistPolicy(artistId), queryFn: () => centerApi.artists({ artist_id: artistId, limit: 5 }) });
  if (query.isPending) return <ListSkeleton rows={1} />;
  if (query.isError) return <p className="text-sm text-muted-foreground">{errorMessage(query.error, "Couldn’t load the monitoring settings.")}</p>;
  // a follow by library artist wins over an older one by MusicBrainz identity
  const row = query.data.items.find((a) => a.artist_id === artistId) ?? query.data.items[0] ?? null;
  const monitored = row !== null && row.state !== "off";
  return (
    <div className="grid min-w-0 gap-2 text-sm" data-testid="artist-watch-policy" data-state={row ? `${row.followed ? "followed" : "not-followed"}:${row.state}` : "none"}>
      <p>{followStateText(row, name)}</p>
      {monitored && row && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            {row.state === "paused" && <ToneBadge tone="warning">{row.paused_reason === "cap" ? "Paused: over your limit" : "Paused"}</ToneBadge>}
            <span className="text-muted-foreground">{row.profile ? `Profile ${row.profile.name}${row.profile.official ? " (official)" : ""}` : "No monitoring profile"}</span>
          </div>
          {Object.keys(row.policy).length > 0 && <PolicyList policy={row.policy} profileName={row.profile?.name} testId="artist-watch-policy-list" />}
          <p className="text-muted-foreground">
            {row.last_success_at ? `Last successful catalog check ${formatRelativeTime(row.last_success_at)}` : "Not checked in a catalog yet"}
            {row.state === "active" && row.next_check_at ? ` · next check ${formatRelativeTime(row.next_check_at)}` : ""}
          </p>
          <CatalogNotice catalog={query.data.catalog} />
        </>
      )}
      {row && (
        <Link href="/watch/artists" className="justify-self-start underline underline-offset-4">
          Manage on Monitored artists
        </Link>
      )}
    </div>
  );
}

export const Policy: ArtistWatchPart = { available: true, heading: "Monitoring settings", Component: PolicyPart, permission: "collections.use" };
