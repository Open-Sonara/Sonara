/**
 * Sonara Visualizer (Phase 44): the page's one analysis. Pictures, components of modules (`audio.analysis`) and lights all
 * read the same `AnalysisHub`, so a song is analysed once however many look at it, and not at all while nobody does.
 *
 * The clock follows what the player shows: this page's own playback, or the device that holds playback. The sound itself can
 * only be heard here when it goes through this page's audio graph (`audible`); for the rest whoever opens a picture adds
 * other sources: `(await pageHub()).addSource(createStoredSource(…))`.
 *
 * Nothing here is part of the first load: the hub comes with `import()` when somebody asks for it. It only reads the player.
 * Not desktop-synced; no `next/*` imports.
 */
import { interpolatePosition } from "@/lib/connect/protocol";
import { readPosition } from "@/lib/player/position";
import type { AnalysisHub } from "@/lib/visualizer/analysis/hub";
import type { Clock } from "@/lib/visualizer/analysis/sources/types";
import { selectRemoteDevice, selectRemoteState, useConnectStore } from "@/stores/connect-store";
import { effectiveSpeed, usePlaybackSettings } from "@/stores/playback-settings-store";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useVideoStore } from "@/stores/video-store";

/** Embedded players (YouTube and others) make their own sound; Sonara's own videos go through the player's audio graph. */
function embeddedVideoPlays(): boolean {
  const { active, phase } = useVideoStore.getState();
  return phase === "video" && active !== null && active.link.video.playback.type !== "file";
}

/** What plays, for the analysis: this page's player, or the other device that holds playback. */
export function playerClock(): Clock {
  const remote = () => selectRemoteDevice(useConnectStore.getState()) !== null;
  const theirs = () => selectRemoteState(useConnectStore.getState());
  const track = () => selectCurrentEntry(usePlayerStore.getState())?.track ?? null;
  return {
    position() {
      if (remote()) {
        const state = theirs();
        return state?.track_id ? interpolatePosition(state, useConnectStore.getState().stateAt, Date.now()) / 1000 : null;
      }
      return track() ? (readPosition() ?? usePlayerStore.getState().currentTime) : null;
    },
    duration() {
      if (remote()) return (theirs()?.duration_ms ?? 0) / 1000;
      const { duration } = usePlayerStore.getState();
      return duration > 0 ? duration : (track()?.duration_ms ?? 0) / 1000;
    },
    playing: () => (remote() ? theirs()?.playing === true : usePlayerStore.getState().isPlaying && track() !== null),
    // How fast the other device plays isn't in what it reports.
    rate: () => (remote() ? 1 : effectiveSpeed(usePlaybackSettings.getState())),
    trackId: () => (remote() ? (theirs()?.track_id ?? null) : (track()?.id ?? null)),
    audible: () => !remote() && !embeddedVideoPlays(),
  };
}

let hub: Promise<AnalysisHub> | null = null;

/** The page's hub, made the first time somebody asks. It stays: without subscribers it holds nothing and does nothing. */
export function pageHub(): Promise<AnalysisHub> {
  hub ??= Promise.all([import("@/lib/visualizer/analysis/hub"), import("@/lib/visualizer/analysis/sources/live")]).then(
    ([analysis, live]) => new analysis.AnalysisHub({ clock: playerClock(), sources: [live.createLiveSource()] }),
    (error: unknown) => {
      hub = null; // the files didn't load: the next one who asks tries again
      throw error;
    },
  );
  return hub;
}
