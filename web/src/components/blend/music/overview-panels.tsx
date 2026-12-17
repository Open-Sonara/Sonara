"use client";

/**
 * Sonara Blend (Phase 42), W2: W2's panels on a Blend's Overview: the first tracks of the playlist with their reasons
 * and the way to the whole playlist, and the newest discoveries with the way to all of them.
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { BlendTrackList } from "@/components/blend/shared/blend-track-list";
import { itemTitle } from "@/components/blend/votes/ballot";
import { Skeleton } from "@/components/ui/skeleton";
import { blendsApi, retryBlends } from "@/lib/blend/api";
import { discoveriesApi, discoveryKeys, whereText } from "@/lib/blend/discoveries";
import { blendKeys } from "@/lib/blend/keys";
import { blendHref } from "@/lib/blend/nav";
import { sizeText } from "@/lib/blend/playlist";
import type { BlendDetail } from "@/lib/blend/types";
import { PageSection, QueryProblem } from "./page-parts";

export const OVERVIEW_TRACKS = 5;
export const OVERVIEW_DISCOVERIES = 3;

const linkClass = "w-fit rounded-sm text-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";

export function PlaylistPanel({ blend }: { blend: BlendDetail }) {
  const tracks = useQuery({ queryKey: blendKeys.tracks(blend.id), queryFn: () => blendsApi.tracks(blend.id), retry: retryBlends });
  const href = blendHref(blend.id, "/playlist");
  return (
    <PageSection title="Playlist" headingId="blend-overview-playlist" description={tracks.data?.snapshot ? sizeText(tracks.data.snapshot) : undefined} testId="blend-overview-playlist">
      {tracks.isPending ? (
        <Skeleton className="h-40 max-w-3xl" />
      ) : tracks.isError ? (
        <QueryProblem error={tracks.error} title="Couldn’t load the playlist" onRetry={() => void tracks.refetch()} />
      ) : (
        <div className="grid min-w-0 gap-2">
          <BlendTrackList
            items={tracks.data.items.slice(0, OVERVIEW_TRACKS)}
            playScope={tracks.data.items}
            label="The first tracks of the playlist"
            blendId={blend.id}
            selectable={false}
            showAlbum={false}
            empty={<p className="text-sm text-muted-foreground">No track of this playlist is one you can see.</p>}
            testId="blend-overview-tracks"
          />
          <Link href={href} className={linkClass}>
            {tracks.data.items.length > OVERVIEW_TRACKS ? `See all ${tracks.data.items.length.toLocaleString("en-US")} tracks` : "Open the playlist"}
          </Link>
        </div>
      )}
    </PageSection>
  );
}

export function DiscoveriesPanel({ blend }: { blend: BlendDetail }) {
  const list = useQuery({ queryKey: [...discoveryKeys.list(blend.id, "new"), "overview"], queryFn: () => discoveriesApi.list(blend.id, "new"), retry: retryBlends });
  if (list.isPending) return <Skeleton className="h-24 max-w-3xl" />;
  if (list.isError) return <QueryProblem error={list.error} title="Couldn’t load the discoveries" onRetry={() => void list.refetch()} />;
  const items = list.data.items;
  if (items.length === 0) return null;
  return (
    <PageSection title="New discoveries" headingId="blend-overview-discoveries" testId="blend-overview-discoveries">
      <ul className="grid gap-1.5">
        {items.slice(0, OVERVIEW_DISCOVERIES).map((d) => (
          <li key={d.id} className="grid min-w-0 gap-0.5">
            <span className="text-sm font-medium break-words">{itemTitle(d)}</span>
            <span className="text-xs text-muted-foreground">
              {[d.reason?.text, whereText(d)].filter(Boolean).join(" · ")}
            </span>
          </li>
        ))}
      </ul>
      <Link href={blendHref(blend.id, "/discoveries")} className={linkClass}>
        {items.length > OVERVIEW_DISCOVERIES || list.data.next_cursor ? "See all discoveries" : "Open the discoveries"}
      </Link>
    </PageSection>
  );
}
