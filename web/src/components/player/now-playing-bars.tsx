import { cn } from "@/lib/utils";

/** The current track's marker: bars that bounce while it plays and rest when paused (still with reduced motion). */
export function NowPlayingBars({ playing, className }: { playing: boolean; className?: string }) {
  return (
    <span aria-hidden className={cn("now-playing-bars", className)} data-playing={playing || undefined} data-testid="now-playing-bars">
      <span />
      <span />
      <span />
      <span />
    </span>
  );
}
