"use client";

import { cn } from "@/lib/utils";
import { RemoteBanner } from "@/components/connect/device-picker";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { ThemeAreaBackground } from "@/components/layout/theme-bridge";
import { ModuleSlot } from "@/components/modules/slots";
import { NowPlayingInfo } from "./now-playing-info";
import { PlayerExtras } from "./player-extras";
import { StreamQualityBadge } from "./sound-controls";
import { AddCurrentToPlaylist, FavoriteButton, SeekBar, TransportControls } from "./player-controls";

/**
 * Persistent desktop player (≥ 768px): the track (with a quiet quality chip and modules' player.extra content under
 * the artists), the transport above the seek line, and the grouped controls on the right. The layout variants
 * (standard, centered, compact, floating) are CSS grid areas on the same markup (theme-components.css).
 */
export function PlayerBar({ className }: { className?: string }) {
  const { track: shownTrack } = useDisplayedTrack();
  return (
    <section aria-label="Player" data-testid="player-bar" className={cn("relative isolate border-t border-sidebar-border", className)}>
      <ThemeAreaBackground area="player" />
      <div className="grid h-20 grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_minmax(0,1fr)] items-center gap-4 px-5 lg:px-7" data-pb-grid>
        <div className="flex min-w-0 items-center gap-2" data-pb-info>
          <NowPlayingInfo
            className="min-w-0"
            meta={
              shownTrack ? (
                // Hidden (never clipped) when the column is too narrow for it: see [data-pb-meta] in theme-components.css.
                <div className="mt-1 flex min-w-0 items-center gap-1.5" data-pb-meta>
                  <StreamQualityBadge />
                  <ModuleSlot slot="player.extra" context={{ track_id: shownTrack.id }} className="min-w-0 overflow-hidden" />
                </div>
              ) : undefined
            }
          />
          <FavoriteButton />
          <AddCurrentToPlaylist />
        </div>

        <div className="flex min-w-0 flex-col items-center gap-1.5" data-pb-center>
          <div data-pb-transport>
            <TransportControls />
          </div>
          <div className="flex w-full justify-center" data-pb-seek>
            <SeekBar className="max-w-xl" />
          </div>
        </div>

        <PlayerExtras />
      </div>
      <RemoteBanner />
    </section>
  );
}
