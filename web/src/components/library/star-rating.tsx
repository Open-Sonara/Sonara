"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Star } from "lucide-react";
import { useCallback, useState } from "react";
import { toast } from "sonner";
import { ratingsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { RATING_VALUES, nextRating, ratingLabel, withTrackRating } from "@/lib/library/ratings";
import { cn } from "@/lib/utils";

/** Roots whose cached data can contain tracks. */
// "metadata" is left out on purpose: patching the editor's query would reset an open edit form.
const TRACK_ROOTS = new Set(["tracks", "albums", "artists", "search", "favorites", "playlists", "history", "smart", "duplicates"]);

/**
 * Rate a track (or clear it with null). Updates every cached track
 * optimistically, rolls back on failure, and refreshes smart playlists after.
 */
export function useRateTrack() {
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: ({ trackId, rating }: { trackId: string; rating: number | null }) => (rating === null ? ratingsApi.clear(trackId) : ratingsApi.set(trackId, rating)),
    onMutate: async ({ trackId, rating }) => {
      const matches = queryClient.getQueryCache().findAll({ predicate: (q) => typeof q.queryKey[0] === "string" && TRACK_ROOTS.has(q.queryKey[0]) });
      const snapshot = matches.map((q) => [q.queryKey, q.state.data] as const);
      for (const q of matches) {
        if (q.state.data !== undefined) queryClient.setQueryData(q.queryKey, withTrackRating(q.state.data, trackId, rating));
      }
      return { snapshot };
    },
    onError: (error, _vars, context) => {
      for (const [key, data] of context?.snapshot ?? []) queryClient.setQueryData(key, data);
      toast.error(errorMessage(error, "Couldn’t save the rating."));
    },
    onSuccess: (_d, { rating }) => toast.success(rating === null ? "Rating cleared" : `Rated ${ratingLabel(rating).toLowerCase()}`),
    // Smart playlists that use ratings refresh on the server; reload playlist data.
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ["playlists"] }),
  });
  return useCallback((trackId: string, rating: number | null) => mutation.mutate({ trackId, rating }), [mutation]);
}

/** Five clickable stars; clicking the current rating clears it. */
export function StarRating({
  trackId,
  rating,
  title,
  size = "md",
  onChange,
}: {
  trackId: string;
  rating: number | null | undefined;
  title: string;
  size?: "sm" | "md";
  /** Called with the new rating (for callers that keep their own copy). */
  onChange?: (rating: number | null) => void;
}) {
  const rate = useRateTrack();
  const [hover, setHover] = useState<number | null>(null);
  const shown = hover ?? rating ?? 0;
  return (
    <div className="inline-flex items-center gap-0.5" role="radiogroup" aria-label={`Your rating for ${title}`} onMouseLeave={() => setHover(null)} data-testid="star-rating">
      {RATING_VALUES.map((value) => (
        <button
          key={value}
          type="button"
          role="radio"
          aria-checked={rating === value}
          aria-label={`${value} star${value === 1 ? "" : "s"}${rating === value ? " (click to clear)" : ""}`}
          onMouseEnter={() => setHover(value)}
          onFocus={() => setHover(value)}
          onBlur={() => setHover(null)}
          onClick={() => {
            const next = nextRating(rating, value);
            rate(trackId, next);
            onChange?.(next);
          }}
          className={cn("grid place-items-center rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring", size === "sm" ? "size-5" : "size-7")}
        >
          <Star className={cn(size === "sm" ? "size-3.5" : "size-5", value <= shown ? "fill-current text-brand" : "text-muted-foreground")} aria-hidden />
        </button>
      ))}
      <span className="sr-only" aria-live="polite">
        {ratingLabel(rating)}
      </span>
    </div>
  );
}
