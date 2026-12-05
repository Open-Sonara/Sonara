/**
 * Sonara Watch (Phase 37): what every part of a release's Watch panel gets. The panel appears on the album page
 * (which knows only the album: a part finds the release group with `GET /watch/releases?album_id=`) and on WX's
 * release detail page `/watch/releases/[id]` (which knows the release group, and maybe its album). Each part lives in
 * its own file and is owned by its builder; `release-watch-panel.tsx` (WX) composes them and leaves out a part whose
 * `available` is false.
 */
import type { ComponentType } from "react";
import type { UUID } from "@/lib/api/types";

export interface ReleaseWatchPartProps {
  /** The release group, when the page knows it (the release detail page). */
  releaseGroupId?: UUID | null;
  /** The local album, when there is one (the album page always passes it). */
  albumId?: UUID | null;
  title: string;
  /** Where the panel is: the album page already shows the album's completeness, so a part may leave that out there. */
  surface: "album" | "release";
}

export interface ReleaseWatchPart {
  /** False until the part's builder ships it: the panel then leaves it out entirely (no placeholder). */
  available: boolean;
  /** The part's heading inside the panel. */
  heading: string;
  Component: ComponentType<ReleaseWatchPartProps>;
  /** Where the part shows (all surfaces when left out): a part the album page already covers lists only "release". */
  surfaces?: readonly ReleaseWatchPartProps["surface"][];
}
