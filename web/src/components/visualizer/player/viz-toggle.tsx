"use client";

/**
 * Sonara Visualizer (Phase 44): the player's Visualizer button (the bar, the full-screen player's header) and its row in
 * the bar's "More". It opens the picture where this device opens it (Settings → Visualizer → this device), or closes it.
 */
import { Waves } from "lucide-react";
import { EMPTY_QUEUE_REASON, PlayerButton } from "@/components/player/player-controls";
import { cn } from "@/lib/utils";
import { toggleViz, useVizPlayer, type VizPlace } from "@/lib/viz-app/player";
import { selectHasQueue, usePlayerStore } from "@/stores/player-store";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { useVizAvailable, useVizDevice } from "./use-viz";

export const VIZ_SHORTCUT = "V";

/** Whether the button does something now, and what. `place`: where it opens (the device's choice when not given). */
export function useVizToggle(place?: VizPlace) {
  const available = useVizAvailable();
  const mode = useVizPlayer((s) => s.mode);
  const { settings } = useVizDevice(available);
  const localQueue = usePlayerStore(selectHasQueue);
  const { track } = useDisplayedTrack();
  const openAs = place ?? settings.open_as;
  // The view lives in the full-screen player, which needs a song; immersive and ambient also rest without one.
  const disabled = mode === null && openAs === "view" && !localQueue && !track;
  // In the full-screen player (`place` given) the button brings the artwork back and the player stays.
  return { available, pressed: mode !== null, disabled, toggle: () => toggleViz(openAs, { keepPlayer: place !== undefined }) };
}

/** The Visualizer's button. In the full-screen player it shows the picture in place of the artwork (`place="view"`). */
export function VisualizerToggle({ size = "sm", className, testId = "player-visualizer-toggle", place }: { size?: "sm" | "md"; className?: string; testId?: string; place?: VizPlace }) {
  const { available, pressed, disabled, toggle } = useVizToggle(place);
  if (!available) return null;
  return (
    <PlayerButton
      label="Visualizer"
      tooltip={`Visualizer (${VIZ_SHORTCUT})`}
      pressed={pressed}
      onClick={toggle}
      disabled={disabled}
      disabledReason={EMPTY_QUEUE_REASON}
      size={size}
      className={cn(className)}
      testId={testId}
    >
      <Waves className="size-4" aria-hidden />
    </PlayerButton>
  );
}
