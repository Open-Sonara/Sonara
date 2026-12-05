"use client";

/**
 * Sonara Watch (Phase 37): a release's Watch panel (§53.31), on the album page (before the completeness panel) and on
 * WX's release detail page. WX owns the composition (order, headings); each part is its builder's file. A part that
 * isn't available yet, or doesn't show on this surface, is left out entirely, and with none left the panel doesn't
 * render: no placeholders. On the album page the panel links to the release's page once the album's release group
 * is known.
 */
import { useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canUseWatch } from "@/lib/watch/nav";
import { releaseKeys, watchReleaseApi } from "@/lib/watch/release";
import { Completeness } from "./completeness";
import { Lifecycle } from "./lifecycle";
import { Monitoring } from "./monitoring";
import { Reminder } from "./reminder";
import type { ReleaseWatchPart, ReleaseWatchPartProps } from "./types";

/** The parts in the panel's order. */
export const RELEASE_WATCH_PARTS: readonly ReleaseWatchPart[] = [Lifecycle, Reminder, Monitoring, Completeness];

export function availableReleaseParts(parts: readonly ReleaseWatchPart[] = RELEASE_WATCH_PARTS, surface?: ReleaseWatchPartProps["surface"]): ReleaseWatchPart[] {
  return parts.filter((p) => p.available && (!surface || !p.surfaces || p.surfaces.includes(surface)));
}

/** On the album page: a link to the release's own page, once the album's release group is known. */
function ReleasePageLink({ albumId }: { albumId: string }) {
  const found = useQuery({ queryKey: releaseKeys.forAlbum(albumId), queryFn: () => watchReleaseApi.forAlbum(albumId), retry: false, staleTime: 5 * 60_000 });
  const group = found.data?.items[0];
  if (!group) return null;
  return (
    <Link href={`/watch/releases/${group.release_group_id}`} className="inline-flex items-center gap-1 text-sm font-medium underline-offset-4 hover:underline" data-testid="release-watch-page-link">
      Release details <ChevronRight className="size-4" aria-hidden />
    </Link>
  );
}

export function ReleaseWatchPanel(props: ReleaseWatchPartProps) {
  const user = useCurrentUser();
  const parts = availableReleaseParts(RELEASE_WATCH_PARTS, props.surface);
  if (!canUseWatch(user) || parts.length === 0 || (!props.releaseGroupId && !props.albumId)) return null;
  return (
    <section aria-labelledby="release-watch-title" className="grid min-w-0 gap-3" data-testid="release-watch">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="release-watch-title" className="text-lg font-semibold tracking-tight">
          Watch
        </h2>
        {props.surface === "album" && props.albumId && <ReleasePageLink albumId={props.albumId} />}
      </div>
      {parts.map(({ heading, Component }) => (
        <div key={heading} className="grid min-w-0 gap-2">
          <h3 className="text-sm font-medium text-muted-foreground">{heading}</h3>
          <Component {...props} />
        </div>
      ))}
    </section>
  );
}
