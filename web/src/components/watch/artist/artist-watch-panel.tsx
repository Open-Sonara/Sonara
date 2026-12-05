"use client";

/**
 * Sonara Watch (Phase 37): an artist page's Watch panel (§53.31), in the overview tab after the albums. WX owns the
 * composition (order, headings); each part is its builder's file. A part that isn't available yet, or needs a
 * permission the person lacks, is left out entirely, and with none left the panel doesn't render: no placeholders.
 */
import type { User } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { canUseWatch } from "@/lib/watch/nav";
import { Activity } from "./activity";
import { Discoveries } from "./discoveries";
import { Follow } from "./follow";
import { Policy } from "./policy";
import { Releases } from "./releases";
import { Schedule } from "./schedule";
import type { ArtistWatchPart } from "./types";

/** The parts in the panel's order. */
export const ARTIST_WATCH_PARTS: readonly ArtistWatchPart[] = [Follow, Schedule, Releases, Policy, Activity, Discoveries];

export function availableArtistParts(parts: readonly ArtistWatchPart[] = ARTIST_WATCH_PARTS, user?: Pick<User, "permissions"> | null): ArtistWatchPart[] {
  return parts.filter((p) => p.available && (!p.permission || user === undefined || hasPermission(user, p.permission)));
}

export function ArtistWatchPanel({ artistId, name }: { artistId: string; name: string }) {
  const user = useCurrentUser();
  const parts = availableArtistParts(ARTIST_WATCH_PARTS, user ?? null);
  if (!canUseWatch(user) || parts.length === 0) return null;
  return (
    <section aria-labelledby="artist-watch-title" className="grid min-w-0 gap-3" data-testid="artist-watch">
      <h2 id="artist-watch-title" className="text-lg font-semibold tracking-tight">
        Watch
      </h2>
      {parts.map(({ heading, Component }) => (
        <div key={heading} className="grid min-w-0 gap-2">
          <h3 className="text-sm font-medium text-muted-foreground">{heading}</h3>
          <Component artistId={artistId} name={name} />
        </div>
      ))}
    </section>
  );
}
