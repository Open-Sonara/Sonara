/**
 * Sonara Watch (Phase 37): what every part of an artist page's Watch panel gets. Each part lives in its own file and
 * is owned by its builder; `artist-watch-panel.tsx` (WX) composes them and leaves out a part whose `available` is
 * false, or whose `permission` the person lacks.
 */
import type { ComponentType } from "react";
import type { Permission, UUID } from "@/lib/api/types";

export interface ArtistWatchPartProps {
  artistId: UUID;
  name: string;
}

export interface ArtistWatchPart {
  /** False until the part's builder ships it: the panel then leaves it out entirely (no placeholder). */
  available: boolean;
  /** The part's heading inside the panel. */
  heading: string;
  Component: ComponentType<ArtistWatchPartProps>;
  /** Shown only to people with this permission (library.stream is checked for the whole panel). */
  permission?: Permission;
}
