import type { ReviewCounts, ReviewEnrichmentItem, ReviewMoodItem, ReviewPage } from "@/lib/api/types";

/** Drops one suggestion; the track disappears once it has none left. */
export function withoutSuggestion(page: ReviewPage<ReviewMoodItem> | undefined, trackId: string, moodId: string): ReviewPage<ReviewMoodItem> | undefined {
  if (!page) return page;
  let removedTrack = false;
  const items: ReviewMoodItem[] = [];
  for (const item of page.items) {
    if (item.track.id !== trackId) {
      items.push(item);
      continue;
    }
    const suggestions = item.suggestions.filter((s) => s.id !== moodId);
    if (suggestions.length > 0) items.push({ ...item, suggestions });
    else removedTrack = true;
  }
  return { items, total: removedTrack ? Math.max(0, page.total - 1) : page.total };
}

/** Drops a track from the MusicBrainz review list (accepted or dismissed). */
export function withoutEnrichment(page: ReviewPage<ReviewEnrichmentItem> | undefined, trackId: string): ReviewPage<ReviewEnrichmentItem> | undefined {
  if (!page) return page;
  const items = page.items.filter((i) => i.track.id !== trackId);
  return { items, total: items.length < page.items.length ? Math.max(0, page.total - 1) : page.total };
}

/** Lowers one dashboard count (never below zero). */
export function decrementCount(counts: ReviewCounts | undefined, key: keyof ReviewCounts, by = 1): ReviewCounts | undefined {
  if (!counts) return counts;
  return { ...counts, [key]: Math.max(0, counts[key] - by) };
}

export function totalToReview(counts: Pick<ReviewCounts, "enrichment" | "genres" | "moods">): number {
  return counts.enrichment + counts.genres + counts.moods;
}

/** How sure an automatic assignment is, in words. */
export function confidenceLabel(confidence: number): string {
  if (confidence >= 0.8) return "high confidence";
  if (confidence >= 0.5) return "medium confidence";
  return "low confidence";
}
