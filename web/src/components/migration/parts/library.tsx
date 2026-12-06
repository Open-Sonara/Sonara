/**
 * Sonara Migration (Phase 38), ML: options for playlists, smart playlists, favorites, ratings, follows and tags in the
 * wizard (playlist conflict mode, rating conversion, favorite-from-rating, CSV column mapping preview) and the smart
 * playlist compatibility table for the review center. Owned by ML; set `available` to true once each part works.
 */
import type { CategoryOptionsPart, JobPartProps, MigrationPart } from "./types";

function LibraryOptionsPart(): null {
  return null;
}

function SmartCompatibilityPart(): null {
  return null;
}

/** Wizard steps `categories`/`matching`: options per library data category. */
export const LibraryOptions: CategoryOptionsPart = {
  available: false,
  owner: "ML",
  heading: "Playlists and library data",
  categories: ["playlists", "smart_playlists", "favorites", "ratings", "follows", "tags"],
  Component: LibraryOptionsPart,
};

/** Job page and review center: which smart playlist rules translate, partly translate or don't. */
export const SmartCompatibility: MigrationPart<JobPartProps> = { available: false, owner: "ML", heading: "Smart playlist rules", Component: SmartCompatibilityPart };
