/**
 * Sonara Watch (Phase 37), WX: on the release detail page, what's owned of this release and what's missing, through Collections' catalog; on the album page (`surface` "album") Collections' own completeness panel already shows it, so this part renders nothing there. Owned by WX; set `available` to true once it works.
 */
import type { ReleaseWatchPart } from "./types";

function CompletenessPart(): null {
  return null;
}

export const Completeness: ReleaseWatchPart = { available: false, heading: "Completeness", Component: CompletenessPart };
