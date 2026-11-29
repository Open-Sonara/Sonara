import type { MarkerSet, SeekBarMarker, SeekBarRange } from "@/lib/api/types";

/**
 * Seek bar markers from modules (`seek_bar_markers`): ticks with labels and shaded ranges for the playing track.
 * Screen readers hear them in the slider's value text ("1:01 of 3:20, Verse 2, in Silence").
 */

/** Several modules' sets as one, ordered by position; ranges with a start after their end are dropped. */
export function mergeMarkerSets(sets: (MarkerSet | null | undefined)[]): MarkerSet {
  const markers: SeekBarMarker[] = [];
  const ranges: SeekBarRange[] = [];
  for (const set of sets) {
    for (const m of set?.markers ?? []) if (Number.isFinite(m.position_ms) && m.position_ms >= 0) markers.push(m);
    for (const r of set?.ranges ?? []) if (Number.isFinite(r.start_ms) && Number.isFinite(r.end_ms) && r.end_ms > r.start_ms) ranges.push(r);
  }
  markers.sort((a, b) => a.position_ms - b.position_ms);
  ranges.sort((a, b) => a.start_ms - b.start_ms);
  return { markers, ranges };
}

/** How close (ms) a position must be to a marker to count as "at" it: 2 s, or 1.5% of a long track. */
export function markerTolerance(durationMs: number): number {
  return Math.max(2000, durationMs > 0 ? durationMs * 0.015 : 0);
}

/** The marker nearest to a position within the tolerance, or null. */
export function nearestMarker(positionMs: number, set: MarkerSet | null | undefined, toleranceMs: number): SeekBarMarker | null {
  let best: SeekBarMarker | null = null;
  for (const m of set?.markers ?? []) {
    const d = Math.abs(m.position_ms - positionMs);
    if (d <= toleranceMs && (!best || d < Math.abs(best.position_ms - positionMs))) best = m;
  }
  return best;
}

/** The ranges a position is inside. */
export function rangesAt(positionMs: number, set: MarkerSet | null | undefined): SeekBarRange[] {
  return (set?.ranges ?? []).filter((r) => positionMs >= r.start_ms && positionMs < r.end_ms);
}

/** What to add to the slider's value text for a position: the marker it's at and the ranges it's in. */
export function describePosition(positionMs: number, durationMs: number, set: MarkerSet | null | undefined): string {
  const parts: string[] = [];
  const marker = nearestMarker(positionMs, set, markerTolerance(durationMs));
  if (marker) parts.push(marker.label);
  for (const r of rangesAt(positionMs, set)) parts.push(`in ${r.label}`);
  return parts.join(", ");
}

/** A position as a percentage of the track (0–100), for drawing. */
export function percentOf(ms: number, durationMs: number): number {
  if (!(durationMs > 0)) return 0;
  return Math.min(100, Math.max(0, (ms / durationMs) * 100));
}
