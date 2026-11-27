import type { Era } from "@/lib/api/types";

export const UNKNOWN_ERA = "unknown";
export const BEFORE_1950 = "before-1950";

/** "1990–1999", "Before 1950", or an explanation for tracks without a year. */
export function eraRange(era: Pick<Era, "id" | "start_year" | "end_year">): string {
  if (era.id === UNKNOWN_ERA) return "No release year in the tags";
  if (era.id === BEFORE_1950 || (era.start_year === null && era.end_year !== null)) return `Before ${(era.end_year ?? 1949) + 1}`;
  if (era.start_year !== null && era.end_year !== null) return `${era.start_year}–${era.end_year}`;
  return era.start_year !== null ? `From ${era.start_year}` : "";
}

/** A readable title, falling back to the id for an era the API didn't label. */
export function eraTitle(era: Pick<Era, "id" | "label">): string {
  if (era.label) return era.label;
  if (era.id === UNKNOWN_ERA) return "Unknown year";
  if (era.id === BEFORE_1950) return "Before 1950";
  return era.id;
}

export function eraCounts(era: Pick<Era, "track_count" | "album_count">): string {
  const tracks = `${era.track_count.toLocaleString()} track${era.track_count === 1 ? "" : "s"}`;
  const albums = `${era.album_count.toLocaleString()} album${era.album_count === 1 ? "" : "s"}`;
  return `${tracks} · ${albums}`;
}

/** Before 1950 first, decades in order, unknown last. */
export function sortEras<T extends Pick<Era, "id" | "start_year">>(eras: T[]): T[] {
  const rank = (era: T) => (era.id === BEFORE_1950 ? -Infinity : era.id === UNKNOWN_ERA ? Infinity : (era.start_year ?? 0));
  return [...eras].sort((a, b) => rank(a) - rank(b));
}

/** Era ids are lower-case words, digits and hyphens ("1990s", "before-1950", "unknown"). */
export function isEraId(value: string): boolean {
  return /^[a-z0-9-]{1,32}$/.test(value);
}
