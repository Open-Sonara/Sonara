/**
 * Phase 32: the videos a handoff can drive (lib/videos/handoff). Each tells the person's own actions on the video's
 * controls (pause, play, seek, mute) apart from the handoff's, so taking over and following stay in step.
 */
import type { SurfaceEvent, VideoSurface } from "./handoff";

type Emit = (event: SurfaceEvent) => void;
const clock = () => performance.now();

/**
 * A <video> element (a local or server-hosted file): its time is exact, seeks land where asked and its speed can be
 * nudged; frames shown are counted with requestVideoFrameCallback where the browser has it.
 */
export function fileSurface(el: HTMLVideoElement, emit: Emit, now: () => number = clock): VideoSurface & { dispose(): void } {
  let wantPaused = false;
  let ourSeeks = 0;
  let expectedMuted = el.muted;
  let frames = 0;
  let frameRequest: number | null = null;
  const countsFrames = typeof el.requestVideoFrameCallback === "function";
  const onFrame = () => {
    frames += 1;
    frameRequest = el.requestVideoFrameCallback(onFrame);
  };
  if (countsFrames) frameRequest = el.requestVideoFrameCallback(onFrame);

  const handlers: Record<string, () => void> = {
    loadedmetadata: () => emit("metadata"),
    playing: () => emit("playing"),
    waiting: () => emit("waiting"),
    play: () => {
      if (!wantPaused) return;
      wantPaused = false;
      emit("played-by-person");
    },
    pause: () => {
      // The end of the video and errors pause it too; those come as their own events.
      if (!wantPaused && !el.ended && !el.error) emit("paused-by-person");
    },
    seeking: () => {
      if (ourSeeks > 0) ourSeeks -= 1;
      else emit("seeked-by-person");
    },
    seeked: () => emit("seeked"),
    timeupdate: () => emit("time"),
    ended: () => emit("ended"),
    volumechange: () => {
      if (el.muted === expectedMuted) return;
      expectedMuted = el.muted;
      emit(el.muted ? "muted-by-person" : "unmuted-by-person");
    },
  };
  for (const [name, fn] of Object.entries(handlers)) el.addEventListener(name, fn);

  return {
    kind: "file",
    output: {
      element: el,
      setMuted: (muted) => {
        expectedMuted = muted;
        if (el.muted !== muted) el.muted = muted;
      },
      setVolume: (level) => {
        if (el.volume !== level) el.volume = level;
      },
    },
    sample: () => (el.readyState >= 1 ? { seconds: el.currentTime, at: now() } : null),
    duration: () => (Number.isFinite(el.duration) && el.duration > 0 ? el.duration : null),
    paused: () => el.paused,
    // An audio-only file shows no frames: its time alone tells.
    framesPresented: () => (!countsFrames || (el.readyState >= 1 && el.videoWidth === 0) ? null : frames),
    play: () => {
      wantPaused = false;
      void el.play()?.catch(() => undefined);
    },
    pause: () => {
      wantPaused = true;
      el.pause();
    },
    seek: (seconds) => {
      ourSeeks += 1;
      try {
        el.currentTime = seconds;
      } catch {
        ourSeeks -= 1;
      }
    },
    setRate: (rate) => {
      if (el.playbackRate !== rate) el.playbackRate = rate;
    },
    dispose: () => {
      for (const [name, fn] of Object.entries(handlers)) el.removeEventListener(name, fn);
      if (frameRequest !== null) el.cancelVideoFrameCallback?.(frameRequest);
    },
  };
}

/** YouTube's player states (the iframe API's numbers). */
const YT = { ended: 0, playing: 1, paused: 2, buffering: 3 } as const;

/**
 * YouTube's embedded player through its postMessage API (the privacy-enhanced host, `enablejsapi=1`): it starts muted
 * (`mute=1`), reports its state and time a few times a second (`infoDelivery`), and takes `playVideo`, `pauseVideo`,
 * `seekTo`, `mute`, `unMute` and `setVolume`. Its speed can't be nudged smoothly, so it's lined up with seeks only.
 */
export function youtubeSurface(post: (message: string) => void, emit: Emit, now: () => number = clock): VideoSurface & { receive(data: unknown): void } {
  let state = -1;
  let time: number | null = null;
  let timeAt = 0;
  let duration: number | null = null;
  let wantPaused = false;
  /** Started muted by its address. */
  let sentMuted = true;
  let mutedSentAt = 0;
  let sentVolume: number | null = null;
  let reportedMuted: boolean | null = null;
  let seekSentAt = -Infinity;
  const command = (func: string, args: unknown[] = []) => post(JSON.stringify({ event: "command", func, args, id: 1, channel: "widget" }));

  const onState = (next: number) => {
    if (next === state) return;
    state = next;
    if (next === YT.playing) {
      if (wantPaused) {
        wantPaused = false;
        emit("played-by-person");
      }
      emit("playing");
    } else if (next === YT.paused) {
      if (!wantPaused) emit("paused-by-person");
    } else if (next === YT.buffering) emit("waiting");
    else if (next === YT.ended) emit("ended");
  };

  return {
    kind: "embed",
    output: {
      element: null,
      setMuted: (muted) => {
        if (muted === sentMuted) return;
        sentMuted = muted;
        mutedSentAt = now();
        command(muted ? "mute" : "unMute");
      },
      setVolume: (level) => {
        const volume = Math.round(Math.min(1, Math.max(0, level)) * 100);
        if (volume === sentVolume) return;
        sentVolume = volume;
        command("setVolume", [volume]);
      },
    },
    sample: () => (time === null ? null : { seconds: time, at: timeAt }),
    duration: () => duration,
    paused: () => state !== YT.playing,
    framesPresented: () => null,
    play: () => {
      wantPaused = false;
      command("playVideo");
    },
    pause: () => {
      wantPaused = true;
      command("pauseVideo");
    },
    seek: (seconds) => {
      seekSentAt = now();
      time = seconds;
      timeAt = now();
      command("seekTo", [seconds, true]);
    },
    audible: () => (sentMuted || reportedMuted === null ? null : !reportedMuted),
    receive: (data) => {
      if (!data || typeof data !== "object") return;
      const message = data as { event?: unknown; info?: unknown };
      if (message.event === "onStateChange" && typeof message.info === "number") return onState(message.info);
      if ((message.event !== "infoDelivery" && message.event !== "initialDelivery") || !message.info || typeof message.info !== "object") return;
      const info = message.info as { currentTime?: unknown; duration?: unknown; muted?: unknown; playerState?: unknown };
      if (typeof info.duration === "number" && info.duration > 0) duration = info.duration;
      if (typeof info.muted === "boolean") {
        reportedMuted = info.muted;
        // A change the handoff didn't ask for (a second's grace for its own): the person used YouTube's button.
        if (info.muted !== sentMuted && now() - mutedSentAt > 1500) {
          sentMuted = info.muted;
          emit(info.muted ? "muted-by-person" : "unmuted-by-person");
        }
      }
      if (typeof info.playerState === "number") onState(info.playerState);
      if (typeof info.currentTime === "number" && Number.isFinite(info.currentTime)) {
        const at = now();
        // A jump the handoff didn't ask for: the person moved YouTube's own progress bar.
        if (time !== null && state === YT.playing && at - seekSentAt > 2000) {
          const expected = time + (at - timeAt) / 1000;
          if (Math.abs(info.currentTime - expected) > 2) emit("seeked-by-person");
        }
        time = info.currentTime;
        timeAt = at;
        emit("time");
      }
    },
  };
}
