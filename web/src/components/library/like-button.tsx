"use client";

import { Heart } from "lucide-react";
import { useToggleTrackLike } from "@/lib/library/use-likes";
import { cn } from "@/lib/utils";
import { useTrackLiked } from "@/stores/likes-store";

/** Heart toggle for a track (optimistic; shared state across the app). */
export function LikeButton({
  trackId,
  initial,
  title,
  className,
  size = "sm",
}: {
  trackId: string;
  initial: boolean;
  title?: string;
  className?: string;
  size?: "sm" | "md";
}) {
  const liked = useTrackLiked(trackId, initial);
  const toggle = useToggleTrackLike();
  const label = liked ? "Remove from Liked Songs" : "Add to Liked Songs";
  return (
    <button
      type="button"
      aria-pressed={liked}
      aria-label={title ? `${label}: ${title}` : label}
      title={label}
      data-testid="like-button"
      onClick={(event) => {
        event.stopPropagation();
        void toggle(trackId, !liked);
      }}
      onDoubleClick={(event) => event.stopPropagation()}
      className={cn(
        "grid shrink-0 place-items-center rounded-full outline-none transition-[color,transform] duration-150 hover:scale-105 focus-visible:ring-2 focus-visible:ring-ring active:scale-95",
        size === "sm" ? "size-8" : "size-9",
        liked ? "text-brand" : "text-muted-foreground hover:text-foreground",
        className,
      )}
    >
      <Heart className="size-4" fill={liked ? "currentColor" : "none"} aria-hidden />
    </button>
  );
}
