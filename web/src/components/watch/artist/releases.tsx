"use client";

/**
 * Sonara Watch (Phase 37), WR: this artist's release groups with lifecycle, date at its precision and confidence
 * (`/watch/releases?artist_id=`), newest first, filtered by status and type; each opens its release page with the
 * date history and catalog changes.
 */
import { ReleaseList } from "@/components/watch/releases/release-list";
import type { ArtistWatchPart, ArtistWatchPartProps } from "./types";

function ReleasesPart({ artistId, name }: ArtistWatchPartProps) {
  return (
    <ReleaseList
      fixed={{ artist_id: artistId }}
      label={`Releases by ${name}`}
      pageSize={10}
      showArtist={false}
      controls="compact"
      empty={{
        title: "No releases in the catalog yet",
        description: "Releases show up here once this artist’s discography is checked.",
      }}
    />
  );
}

export const Releases: ArtistWatchPart = { available: true, heading: "Releases", Component: ReleasesPart };
