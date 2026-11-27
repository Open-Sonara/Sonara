/** Pure helpers for track ratings (1–5 stars, null = not rated). */

export const RATING_VALUES = [1, 2, 3, 4, 5] as const;

export function isRating(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= 5;
}

export function ratingLabel(rating: number | null | undefined): string {
  if (!isRating(rating)) return "Not rated";
  return `${rating} star${rating === 1 ? "" : "s"}`;
}

/** Clicking the current rating again clears it. */
export function nextRating(current: number | null | undefined, clicked: number): number | null {
  return current === clicked ? null : clicked;
}

const isTrackLike = (value: Record<string, unknown>) => typeof value.id === "string" && typeof value.stream_url === "string";

/**
 * Returns `data` with `rating` replaced on every track object whose id matches,
 * keeping untouched branches identical (so React Query only re-renders what changed).
 */
export function withTrackRating<T>(data: T, trackId: string, rating: number | null): T {
  const visit = (value: unknown, depth: number): unknown => {
    if (depth > 8 || value === null || typeof value !== "object") return value;
    if (Array.isArray(value)) {
      let changed = false;
      const next = value.map((item) => {
        const v = visit(item, depth + 1);
        if (v !== item) changed = true;
        return v;
      });
      return changed ? next : value;
    }
    const obj = value as Record<string, unknown>;
    if (isTrackLike(obj) && obj.id === trackId) return obj.rating === rating ? obj : { ...obj, rating };
    let changed = false;
    const next: Record<string, unknown> = {};
    for (const [key, v] of Object.entries(obj)) {
      const nv = visit(v, depth + 1);
      if (nv !== v) changed = true;
      next[key] = nv;
    }
    return changed ? next : value;
  };
  return visit(data, 0) as T;
}
