/**
 * This app's player as the source of the live wire. `components/visualizer/live-bridge.tsx` starts it once per
 * signed-in person; it's small and has nothing of the engine: the doorbell loads the source link and an analysis only
 * when somebody follows this device.
 *
 * The Visualizer's own view says what it draws (`livePreset`, `livePalette`, `liveMode`, `liveReport`) and may lend its
 * analysis (`sharePageHub`), so that the sound is analysed once. Everything here only reads the player's stores.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { ConnectClient } from "@/lib/connect/connect-client";
import { NO_SOUND_PROCESSING, NO_WEB_AUDIO, analysisSupport } from "@/lib/player/analysis-tap";
import { readPosition } from "@/lib/player/position";
import type { Clock } from "@/lib/visualizer/analysis/sources/types";
import { useConnectStore } from "@/stores/connect-store";
import { effectiveSpeed, usePlaybackSettings } from "@/stores/playback-settings-store";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { startDoorbell, type Doorbell } from "./doorbell";
import type { Controls, Mode, PerformanceInfo, Report, WhyCode, WireTrack } from "./protocol";
import type { HubLike, SourceLink } from "./source-link";

const REPORT_PATH = "/visualizer/sessions/report";

let link: SourceLink | null = null;
let pageHub: HubLike | null = null;
const picture: { preset: { ref: string | null; controls: Controls; document: unknown } | null; palette: { colors: string[]; source: string } | null; mode: Mode } = {
  preset: null,
  palette: null,
  mode: "off",
};

/** What plays here, for the analysis and for whoever follows. */
export const playerClock: Clock = {
  position() {
    const s = usePlayerStore.getState();
    if (!selectCurrentEntry(s)) return null;
    return readPosition() ?? s.currentTime;
  },
  duration() {
    const s = usePlayerStore.getState();
    const entry = selectCurrentEntry(s);
    return s.duration > 0 ? s.duration : entry ? entry.track.duration_ms / 1000 : 0;
  },
  // Only what this page itself plays: a remote control's view of another device isn't this device playing.
  playing: () => usePlayerStore.getState().isPlaying && readPosition() !== null,
  rate: () => effectiveSpeed(),
  trackId: () => selectCurrentEntry(usePlayerStore.getState())?.track.id ?? null,
};

function currentTrack(): WireTrack | null {
  const track = selectCurrentEntry(usePlayerStore.getState())?.track;
  if (!track) return null;
  return { id: track.id, title: track.title, artists: track.artists.map((a) => a.name), album: track.album?.title ?? null, explicit: Boolean(track.explicit) };
}

function why(): WhyCode | null {
  const support = analysisSupport();
  if (support.state === "pending") return "not_started";
  if (support.reason === NO_SOUND_PROCESSING) return "ios";
  if (support.reason === NO_WEB_AUDIO) return "no_web_audio";
  return support.state === "unavailable" ? "failed" : null;
}

async function ownHub(): Promise<HubLike> {
  if (pageHub) return pageHub;
  const [{ AnalysisHub }, { createLiveSource }] = await Promise.all([import("@/lib/visualizer/analysis/hub"), import("@/lib/visualizer/analysis/sources/live")]);
  return new AnalysisHub({ clock: playerClock, sources: [createLiveSource()] });
}

const deviceId = () => useConnectStore.getState().deviceId;

function post(body: Record<string, unknown>): Promise<unknown> {
  return api.post(REPORT_PATH, body);
}

/** The Visualizer's view lends its hub while it's open (null when it closes): the sound is then analysed once. */
export function sharePageHub(hub: HubLike | null): void {
  pageHub = hub;
}

export function livePreset(ref: string | null, controls: Controls = {}, document: unknown = null): void {
  picture.preset = { ref, controls, document };
  try {
    link?.setPreset(ref, controls, document);
  } catch {
    // never back into the picture
  }
}

export function livePalette(colors: string[], source: string): void {
  picture.palette = { colors, source };
  try {
    link?.setPalette(colors, source);
  } catch {
    // never back into the picture
  }
}

export function liveMode(mode: Mode): void {
  picture.mode = mode;
  try {
    link?.setMode(mode);
  } catch {
    // never back into the picture
  }
}

/** How the picture runs here, for whoever follows this device. Only over the socket: nobody waits for it otherwise. */
export function livePerformance(performance: PerformanceInfo): void {
  try {
    link?.setPerformance(performance);
  } catch {
    // never back into the picture
  }
}

/** What became of the picture: over the socket when there is one, else `POST /visualizer/sessions/report`. */
export function liveReport(report: Report, client: "web" | "desktop" = "web"): void {
  try {
    if (link) {
      link.report(report);
      return;
    }
    const device = deviceId();
    if (device) void post({ ...report, device_id: device, client }).catch(() => undefined);
  } catch {
    // a report is never worth an error
  }
}

export interface PlayerLive {
  stop(): void;
}

/** Starts listening for people who follow this device. `owner`: whether this tab plays for it (Connect). */
export function startPlayerLive(userId: string, options: { client?: "web" | "desktop"; owner?: () => boolean } = {}): PlayerLive {
  const client = options.client ?? "web";
  const owner = options.owner ?? (() => ConnectClient.current?.isPlaybackTab() ?? false);
  const bell: Doorbell = startDoorbell({
    userId,
    deviceId,
    owner,
    load: async () => {
      const { createSourceLink } = await import("./source-link");
      const made = createSourceLink({
        userId,
        deviceId,
        clock: playerClock,
        track: currentTrack,
        name: () => useConnectStore.getState().devices.find((d) => d.id === deviceId())?.name ?? "",
        watch: (listener) => {
          const a = usePlayerStore.subscribe(listener);
          const b = usePlaybackSettings.subscribe(listener);
          return () => {
            a();
            b();
          };
        },
        hub: ownHub,
        why,
        post,
        client,
      });
      if (picture.preset) made.setPreset(picture.preset.ref, picture.preset.controls, picture.preset.document);
      if (picture.palette) made.setPalette(picture.palette.colors, picture.palette.source);
      made.setMode(picture.mode);
      link = made;
      return {
        wake: () => made.wake(),
        stop: () => {
          made.stop();
          if (link === made) link = null;
        },
      };
    },
  });
  const unsubscribe = useConnectStore.subscribe((s, prev) => {
    if (s.ownerTabId !== prev.ownerTabId) bell.check();
  });
  return {
    stop() {
      unsubscribe();
      bell.stop();
    },
  };
}
