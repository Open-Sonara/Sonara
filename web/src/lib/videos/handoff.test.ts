import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Track } from "@/lib/player/types";
import type { FadeShape, VideoEngine, VideoOutput, VideoOwner } from "@/lib/player/video-bridge";
import { createPlayerStore, selectCurrentEntry } from "@/stores/player-store";
import type { HandoffPhase } from "@/stores/video-store";
import {
  align,
  crossfadeSteps,
  EMBED_TOLERANCE_S,
  fadeShape,
  FILE_TOLERANCE_S,
  HANDOFF_FADE_S,
  MAX_NUDGE,
  PlaybackProbe,
  resumeMoment,
  SEEK_ABOVE_S,
  songMoment,
  VideoHandoff,
  type SurfaceEvent,
  type VideoSurface,
} from "./handoff";
import { videoStart } from "./videos";

// --- timing math --------------------------------------------------------------------------------------------------

describe("where the video starts and where the song resumes", () => {
  const same = { same_recording: true, sync_offset_ms: 1500 };
  const other = { same_recording: false, sync_offset_ms: 0 };

  it("starts the same recording at the song's moment plus the offset, a different version from the start", () => {
    expect(videoStart(42, same)).toEqual({ seconds: 43.5, seamless: true });
    expect(videoStart(0.5, { same_recording: true, sync_offset_ms: -2000 }).seconds).toBe(0);
    expect(videoStart(42, other)).toEqual({ seconds: 0, seamless: false });
  });

  it("maps the video's moment back to the song's through the offset", () => {
    expect(songMoment(same, 43.5)).toBe(42);
    expect(songMoment(same, 1)).toBe(0);
    expect(songMoment(other, 43.5)).toBeNull();
  });

  it("resumes the same recording at the matching moment, a different version where the song was when the video took over", () => {
    expect(resumeMoment(same, 61.5, 12)).toBe(60);
    expect(resumeMoment(same, null, 12)).toBeNull();
    expect(resumeMoment(other, 61.5, 12)).toBe(12);
    expect(resumeMoment(other, 61.5, null)).toBeNull();
  });
});

describe("lining up", () => {
  const file = { tolerance: FILE_TOLERANCE_S, canNudge: true, base: 1, lead: 0.12 };

  it("is in time within ~40 ms for a file and ~150 ms for an embedded player", () => {
    expect(align(0.03, 10, file)).toEqual({ kind: "in-time" });
    expect(align(-0.04, 10, file)).toEqual({ kind: "in-time" });
    expect(align(0.1, 10, { ...file, tolerance: EMBED_TOLERANCE_S, canNudge: false })).toEqual({ kind: "in-time" });
  });

  it("nudges the speed for a small gap: slower when ahead, faster when behind, at most ±10 %", () => {
    const ahead = align(0.025, 10, { ...file, tolerance: 0.02 });
    expect(ahead.kind).toBe("nudge");
    expect(ahead.kind === "nudge" && ahead.rate).toBeCloseTo(0.95);
    const behind = align(-0.055, 10, file);
    expect(behind).toEqual({ kind: "nudge", rate: 1 + MAX_NUDGE });
    expect(align(0.055, 10, { ...file, base: 1.25 })).toEqual({ kind: "nudge", rate: 1.25 * (1 - MAX_NUDGE) });
  });

  it("keeps nudging until well inside the tolerance", () => {
    expect(align(0.03, 10, { ...file, nudging: true }).kind).toBe("nudge");
    expect(align(0.015, 10, { ...file, nudging: true })).toEqual({ kind: "in-time" });
  });

  it("seeks for a big gap, aiming ahead by the time a seek takes", () => {
    expect(align(SEEK_ABOVE_S + 0.3, 20, file)).toEqual({ kind: "seek", to: 20.12 });
    expect(align(-3, 0.05, { ...file, lead: 0 })).toEqual({ kind: "seek", to: 0.05 });
    // An embedded player can't nudge: it seeks for anything past its tolerance.
    expect(align(0.4, 20, { tolerance: EMBED_TOLERANCE_S, canNudge: false, base: 1, lead: 0.5 })).toEqual({ kind: "seek", to: 20.5 });
  });

  it("stops seeking when the seeks are used up: nudges, or accepts when it can't", () => {
    expect(align(1, 20, { ...file, seeksLeft: 0 }).kind).toBe("nudge");
    expect(align(1, 20, { tolerance: EMBED_TOLERANCE_S, canNudge: false, base: 1, lead: 0.5, seeksLeft: 0 })).toEqual({ kind: "in-time" });
  });
});

describe("the crossfade", () => {
  it("is equal-gain for the same recording: the two levels always add up to one", () => {
    const steps = crossfadeSteps(HANDOFF_FADE_S, true);
    expect(steps).toHaveLength(8);
    for (const { song, video } of steps) expect(song + video).toBeCloseTo(1);
    expect(steps.at(-1)).toEqual({ song: 0, video: 1 });
    expect(steps[0].video).toBeCloseTo(0.125);
    expect(fadeShape(true, "in")).toBeUndefined();
  });

  it("is equal-power for a different version: the powers add up to one", () => {
    const steps = crossfadeSteps(HANDOFF_FADE_S, false);
    for (const { song, video } of steps) expect(song ** 2 + video ** 2).toBeCloseTo(1);
    expect(steps.at(-1)!.song).toBeCloseTo(0);
    expect(steps.at(-1)!.video).toBeCloseTo(1);
    expect(steps[3].video).toBeCloseTo(Math.SQRT1_2);
  });

  it("takes the engine's 50 ms steps (at least one)", () => {
    expect(crossfadeSteps(0.3, true)).toHaveLength(6);
    expect(crossfadeSteps(0.5, true)).toHaveLength(10);
    expect(crossfadeSteps(0.01, true)).toHaveLength(1);
  });
});

describe("telling when media really plays", () => {
  it("needs the time to move with the clock on two readings in a row", () => {
    const probe = new PlaybackProbe();
    expect(probe.add(10, 0)).toBe(false);
    expect(probe.add(10.05, 50)).toBe(false);
    expect(probe.add(10.1, 100)).toBe(true);
  });

  it("isn't fooled by a stuck time, a jump or a repeated reading", () => {
    const probe = new PlaybackProbe();
    probe.add(10, 0);
    expect(probe.add(10, 50)).toBe(false); // "canplay" but nothing moves
    expect(probe.add(10.05, 100)).toBe(false);
    expect(probe.add(14, 150)).toBe(false); // a seek, not playback
    expect(probe.add(14.05, 200)).toBe(false);
    expect(probe.add(14.05, 200)).toBe(false); // the same reading again
    expect(probe.add(14.1, 250)).toBe(true);
    probe.reset();
    expect(probe.add(14.15, 300)).toBe(false);
  });

  it("allows for the playback speed", () => {
    const probe = new PlaybackProbe();
    probe.add(0, 0);
    probe.add(0.1, 50, 2);
    expect(probe.add(0.2, 100, 2)).toBe(true);
  });
});

// --- the handoff, with a fake engine and fake media -----------------------------------------------------------------

const clock = { now: 0 };

/** A media clock: plays at a rate, seeks take `latencyMs` to land (it holds still meanwhile). */
class FakeMedia {
  base = 0;
  since = 0;
  holdUntil = 0;
  playing = false;
  rate = 1;
  latencyMs = 0;
  time(): number {
    if (!this.playing) return this.base;
    const from = Math.max(this.since, this.holdUntil);
    return clock.now <= from ? this.base : this.base + ((clock.now - from) / 1000) * this.rate;
  }
  play() {
    if (this.playing) return;
    this.base = this.time();
    this.since = clock.now;
    this.playing = true;
  }
  pause() {
    this.base = this.time();
    this.playing = false;
  }
  seek(seconds: number) {
    this.base = seconds;
    this.since = clock.now;
    this.holdUntil = clock.now + this.latencyMs;
  }
  setRate(rate: number) {
    this.base = this.time();
    this.since = clock.now;
    this.rate = rate;
  }
}

const track = (id: string): Track => ({ id, title: `Track ${id}`, artists: [], album: null, duration_ms: 180_000, artwork_url: null, stream_url: `/api/v1/tracks/${id}/stream` });

interface Fade {
  level: number;
  target: number;
  seconds: number;
  shape?: FadeShape;
  timer?: ReturnType<typeof setTimeout>;
}

/** The audio engine as the handoff sees it, with the real engine's store sync (it plays and pauses the song's deck). */
function fakeEngine(player: ReturnType<typeof createPlayerStore>) {
  const song = new FakeMedia();
  const log: string[] = [];
  const state = {
    song,
    log,
    songFade: { level: 1, target: 1, seconds: 0 } as Fade,
    video: { level: 0, target: 0, seconds: 0, held: true, connected: false, out: null as VideoOutput | null } as Fade & { held: boolean; connected: boolean; out: VideoOutput | null },
    owner: null as VideoOwner | null,
    nextBuffered: false,
    reported: [] as number[],
  };
  const fade = (f: Fade, target: number, seconds: number, shape?: FadeShape, done?: () => void, apply?: () => void) => {
    // Like the engine: a new fade replaces the one in progress.
    clearTimeout(f.timer);
    Object.assign(f, { target, seconds, shape });
    const finish = () => {
      f.level = target;
      apply?.();
      done?.();
    };
    if (seconds <= 0) finish();
    else f.timer = setTimeout(finish, seconds * 1000);
  };
  const applyVideo = () => {
    state.video.out?.setMuted(state.video.held);
    state.video.out?.setVolume(state.video.level);
  };
  const engine: VideoEngine = {
    song: () => ({ position: song.time(), paused: !song.playing, ready: true, rate: 1 }),
    fadeSong: (level, seconds, shape, done) => fade(state.songFade, level, seconds, shape, done),
    playSong: (at) => {
      log.push(`playSong ${at === null ? "here" : at.toFixed(2)}`);
      if (at !== null) song.seek(at);
      song.play();
    },
    pauseSong: () => {
      log.push("pauseSong");
      song.pause();
    },
    seekSong: (at) => {
      log.push(`seekSong ${at.toFixed(2)}`);
      song.seek(at);
    },
    nudgeSong: (rate) => song.setRate(rate ?? 1),
    setOwner: (owner) => {
      state.owner = owner;
    },
    connectVideo: (out) => {
      Object.assign(state.video, { level: 0, held: true, connected: true, out });
      applyVideo();
      return {
        fade: (level, seconds, shape, done) => fade(state.video, level, seconds, shape, done, applyVideo),
        hold: (on) => {
          state.video.held = on;
          applyVideo();
        },
        disconnect: () => {
          state.video.connected = false;
          state.video.out = null;
        },
      };
    },
    preloadNext: () => log.push("preloadNext"),
    nextFromVideo: (seconds) => {
      log.push(`nextFromVideo ${seconds}`);
      if (seconds > 0 && !state.nextBuffered) return false;
      state.owner = null;
      player.getState().handleEnded();
      return true;
    },
    reportProgress: (position) => state.reported.push(position),
  };
  // The engine's sync: a new track takes playback back from a video; otherwise the deck follows "playing".
  let uid = selectCurrentEntry(player.getState())?.uid;
  player.subscribe((s) => {
    const current = selectCurrentEntry(s)?.uid;
    if (current !== uid) {
      uid = current;
      const owner = state.owner;
      state.owner = null;
      owner?.released();
      song.seek(0);
      if (s.isPlaying) song.play();
      return;
    }
    if (state.owner) return;
    if (s.isPlaying) song.play();
    else song.pause();
  });
  return { engine, state };
}

/** A video the handoff drives; `kind` "embed" behaves like YouTube's player (no speed nudges). */
function fakeSurface(kind: "file" | "embed" = "file", frames: { count: number } | null = null) {
  const media = new FakeMedia();
  let loaded = false;
  const output = { muted: true, volume: 0 };
  const surface: VideoSurface = {
    kind,
    output: {
      element: null,
      setMuted: (m) => {
        output.muted = m;
      },
      setVolume: (v) => {
        output.volume = v;
      },
    },
    sample: () => (loaded ? { seconds: media.time(), at: clock.now } : null),
    duration: () => 200,
    paused: () => !media.playing,
    framesPresented: () => frames?.count ?? null,
    play: () => media.play(),
    pause: () => media.pause(),
    seek: (s) => media.seek(s),
    setRate: kind === "file" ? (r) => media.setRate(r) : undefined,
  };
  return {
    surface,
    media,
    output,
    load: () => {
      loaded = true;
    },
  };
}

/** Advances the clock and the timers together, 10 ms at a time. */
function run(ms: number) {
  for (let t = 0; t < ms; t += 10) {
    clock.now += 10;
    vi.advanceTimersByTime(10);
  }
}

function setup({ link = { same_recording: true, sync_offset_ms: 1500 }, playing = true, at = 10, crossfade = 0 } = {}) {
  const player = createPlayerStore();
  player.getState().setQueue([track("a"), track("b"), track("c")], 0, { autoplay: playing });
  player.getState().setProgress(at, 180);
  const { engine, state } = fakeEngine(player);
  state.song.seek(at);
  if (playing) state.song.play();
  const phases: (HandoffPhase | null)[] = [];
  const close = vi.fn();
  const notPaused: boolean[] = [];
  player.subscribe((s) => notPaused.push(s.isPlaying));
  const handoff = new VideoHandoff(
    { engine, player, crossfadeSeconds: () => crossfade, sleepAfterTrack: () => false, setPhase: (p) => phases.push(p), close, now: () => clock.now },
    { link, uid: selectCurrentEntry(player.getState())!.uid },
  );
  const video = fakeSurface();
  return { player, engine, state, handoff, video, phases, close, notPaused };
}

/** Attaches the video, loads its metadata and lets it autoplay. */
function startVideo(ctx: ReturnType<typeof setup>, emit: (e: SurfaceEvent) => void = (e) => ctx.handoff.event(e)) {
  ctx.handoff.attach(ctx.video.surface);
  ctx.video.load();
  emit("metadata");
  ctx.video.media.play();
  emit("playing");
}

describe("handing the song over to its video", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    clock.now = 0;
    localStorage.clear();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps the song playing until the video plays in time, crossfades, then pauses the song silently", () => {
    const ctx = setup();
    const { state, video, handoff, player } = ctx;
    video.media.latencyMs = 120;
    startVideo(ctx);
    // Started muted at the song's moment plus the offset (and a little lead for starting up).
    expect(video.output.muted).toBe(true);
    expect(video.media.base).toBeCloseTo(10 + 0.05 + 1.5, 2);
    expect(handoff.phase).toBe("loading");
    run(200);
    // Really playing now (time moving with the clock); still the song's sound.
    expect(["syncing", "fading", "video"]).toContain(handoff.phase);
    expect(state.song.playing).toBe(true);
    run(3000);
    expect(handoff.phase).toBe("video");
    expect(state.owner).toBe(handoff.owner);
    expect(state.song.playing).toBe(false);
    expect(state.log).toContain("pauseSong");
    expect(state.songFade.level).toBe(0);
    expect(state.songFade.seconds).toBe(0);
    expect(video.output.muted).toBe(false);
    expect(state.video.level).toBe(1);
    // Within ~40 ms of the song when it took over.
    const drift = video.media.time() - (handoff.owner.position() + 1.5);
    expect(Math.abs(drift)).toBeLessThan(0.05);
    // The player never said "paused".
    expect(ctx.notPaused.every(Boolean)).toBe(true);
    expect(player.getState().isPlaying).toBe(true);
    expect(ctx.phases).toEqual(expect.arrayContaining(["loading", "syncing", "fading", "video"]));
  });

  it("crossfades over ~400 ms: the song fades out while the video fades in, equal-gain for the same recording", () => {
    const ctx = setup();
    startVideo(ctx);
    for (let i = 0; i < 300 && ctx.handoff.phase !== "fading"; i += 1) run(10);
    expect(ctx.handoff.phase).toBe("fading");
    expect(ctx.state.songFade).toMatchObject({ target: 0, seconds: HANDOFF_FADE_S, shape: undefined });
    expect(ctx.state.video).toMatchObject({ target: 1, seconds: HANDOFF_FADE_S });
    // The song still plays during the crossfade.
    expect(ctx.state.song.playing).toBe(true);
    run(HANDOFF_FADE_S * 1000);
    expect(ctx.handoff.phase).toBe("video");
    expect(ctx.state.song.playing).toBe(false);
  });

  it("nudges a video that's slightly off instead of seeking it", () => {
    const ctx = setup();
    startVideo(ctx);
    // Make it ~50 ms ahead after the start.
    ctx.video.media.seek(ctx.state.song.time() + 1.5 + 0.05);
    ctx.handoff.event("seeked");
    const rates: number[] = [];
    for (let i = 0; i < 300 && ctx.handoff.phase !== "video"; i += 1) {
      run(10);
      rates.push(ctx.video.media.rate);
    }
    expect(ctx.handoff.phase).toBe("video");
    expect(Math.min(...rates)).toBeLessThan(1);
    expect(Math.min(...rates)).toBeGreaterThanOrEqual(1 - MAX_NUDGE);
    // Back to its normal speed once in time.
    expect(ctx.video.media.rate).toBe(1);
  });

  it("starts a different version from the beginning and takes over as soon as it plays, equal-power", () => {
    const ctx = setup({ link: { same_recording: false, sync_offset_ms: 0 } });
    startVideo(ctx);
    expect(ctx.video.media.base).toBe(0);
    for (let i = 0; i < 100 && ctx.handoff.phase !== "fading"; i += 1) run(10);
    expect(ctx.handoff.phase).toBe("fading");
    expect(ctx.state.songFade.shape).toBeDefined();
    run(500);
    expect(ctx.handoff.phase).toBe("video");
    // Its own time and length show in the player.
    run(250);
    ctx.handoff.event("time");
    expect(ctx.player.getState().duration).toBe(200);
    expect(ctx.player.getState().currentTime).toBeLessThan(2);
  });

  it("waits for frames to be shown where the browser counts them", () => {
    const ctx = setup({ link: { same_recording: false, sync_offset_ms: 0 } });
    const frames = { count: 0 };
    const video = fakeSurface("file", frames);
    ctx.handoff.attach(video.surface);
    video.load();
    video.media.play();
    ctx.handoff.event("playing");
    run(300);
    // The time moves, but no frame was shown yet.
    expect(ctx.handoff.phase).toBe("loading");
    frames.count = 1;
    run(100);
    expect(ctx.handoff.phase).toBe("loading");
    frames.count = 2;
    run(60);
    // Playing: unmuted (still silent), then checked again the way it will be heard.
    expect(ctx.handoff.phase).toBe("syncing");
    expect(video.output.muted).toBe(false);
    run(300);
    expect(ctx.handoff.phase).toBe("syncing");
    frames.count = 4;
    run(60);
    expect(ctx.handoff.phase).toBe("fading");
  });

  it("takes a moving time for playing after a second when the frame count never moves", () => {
    const ctx = setup({ link: { same_recording: false, sync_offset_ms: 0 } });
    const video = fakeSurface("file", { count: 7 });
    ctx.handoff.attach(video.surface);
    video.load();
    video.media.play();
    ctx.handoff.event("playing");
    run(800);
    expect(ctx.handoff.phase).toBe("loading");
    run(500);
    expect(ctx.handoff.phase).toBe("syncing");
    run(1200);
    expect(ctx.handoff.phase).toBe("fading");
  });

  it("leaves the song playing when the video stalls or fails before it took over", () => {
    const ctx = setup();
    startVideo(ctx);
    run(60);
    ctx.handoff.event("waiting");
    ctx.video.media.pause(); // stuck loading
    run(2000);
    expect(ctx.handoff.phase).not.toBe("video");
    expect(ctx.state.song.playing).toBe(true);
    expect(ctx.state.owner).toBeNull();
    ctx.handoff.close(true);
    expect(ctx.close).toHaveBeenCalled();
    expect(ctx.state.song.playing).toBe(true);
    expect(ctx.state.songFade.level).toBe(1);
    expect(ctx.state.video.connected).toBe(false);
    expect(ctx.notPaused.every(Boolean)).toBe(true);
  });

  it("gives up a crossfade that stalls halfway: the song comes back to full", () => {
    const ctx = setup();
    startVideo(ctx);
    for (let i = 0; i < 300 && ctx.handoff.phase !== "fading"; i += 1) run(10);
    run(100);
    ctx.video.media.pause(); // stuck buffering
    ctx.handoff.event("waiting");
    expect(ctx.handoff.phase).toBe("syncing");
    expect(ctx.state.owner).toBeNull();
    expect(ctx.state.songFade.target).toBe(1);
    expect(ctx.state.song.playing).toBe(true);
    run(300);
    // Silent again by its level (it stays unmuted, so it lines up as it will be heard).
    expect(ctx.state.video.level).toBe(0);
  });

  it("takes over a paused song at once when the video plays (opened with the song paused)", () => {
    const ctx = setup({ playing: false });
    startVideo(ctx);
    for (let i = 0; i < 100 && ctx.handoff.phase !== "video"; i += 1) run(10);
    expect(ctx.handoff.phase).toBe("video");
    expect(ctx.player.getState().isPlaying).toBe(true);
    expect(ctx.state.song.playing).toBe(false);
    // No alignment needed: it started at the paused song's moment.
    expect(ctx.video.media.base).toBeCloseTo(11.5, 2);
  });

  it("pauses the song too when the person pauses the video before it took over", () => {
    const ctx = setup();
    startVideo(ctx);
    run(60);
    ctx.video.media.pause();
    ctx.handoff.event("paused-by-person");
    expect(ctx.player.getState().isPlaying).toBe(false);
    expect(ctx.state.song.playing).toBe(false);
    // Playing the song again plays the video again (muted) and lines it up.
    ctx.player.getState().play();
    expect(ctx.video.media.playing).toBe(true);
    run(3000);
    expect(ctx.handoff.phase).toBe("video");
  });

  it("takes over at once when the person unmutes or plays the video", () => {
    const ctx = setup();
    startVideo(ctx);
    run(20);
    ctx.handoff.event("unmuted-by-person");
    expect(ctx.handoff.phase).toBe("fading");
    run(500);
    expect(ctx.handoff.phase).toBe("video");
  });

  it("unmutes the video as soon as it plays, still silent, so it lines up as it will be heard", () => {
    const ctx = setup();
    startVideo(ctx);
    expect(ctx.video.output.muted).toBe(true);
    for (let i = 0; i < 100 && ctx.video.output.muted; i += 1) run(10);
    expect(ctx.video.output.muted).toBe(false);
    expect(ctx.video.output.volume).toBe(0);
    expect(ctx.handoff.phase).toBe("syncing");
  });

  it("keeps the song when the browser refuses sound for the video, until the person's own unmute", () => {
    const ctx = setup();
    startVideo(ctx);
    for (let i = 0; i < 100 && ctx.video.output.muted; i += 1) run(10);
    // The browser pauses the video as it's unmuted (no click on the page yet).
    run(20);
    ctx.video.media.pause();
    ctx.handoff.event("paused-by-person");
    expect(ctx.video.output.muted).toBe(true);
    expect(ctx.player.getState().isPlaying).toBe(true);
    expect(ctx.handoff.phase).toBe("syncing");
    expect(ctx.state.song.playing).toBe(true);
    expect(ctx.state.owner).toBeNull();
    expect(ctx.video.media.playing).toBe(true); // muted again, it plays on
    run(2000);
    expect(ctx.handoff.phase).toBe("syncing"); // no second try on its own
    ctx.handoff.event("unmuted-by-person");
    run(500);
    expect(ctx.handoff.phase).toBe("video");
  });

  it("cancels when the queue moves to another song before the video took over", () => {
    const ctx = setup();
    startVideo(ctx);
    run(60);
    ctx.player.getState().next();
    expect(ctx.close).toHaveBeenCalledOnce();
    expect(ctx.phases.at(-1)).toBeNull();
  });
});

describe("while the video owns playback", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    clock.now = 0;
    localStorage.clear();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  function owned(options?: Parameters<typeof setup>[0]) {
    const ctx = setup(options);
    startVideo(ctx);
    for (let i = 0; i < 400 && ctx.handoff.phase !== "video"; i += 1) run(10);
    expect(ctx.handoff.phase).toBe("video");
    return ctx;
  }

  it("follows the video's time in the player (as the song's time) and counts it as listening", () => {
    const ctx = owned();
    run(1000);
    ctx.handoff.event("time");
    const video = ctx.video.media.time();
    expect(ctx.player.getState().currentTime).toBeCloseTo(video - 1.5, 3);
    expect(ctx.player.getState().duration).toBe(180);
    expect(ctx.handoff.owner.position()).toBeCloseTo(video - 1.5, 3);
    expect(ctx.state.reported.at(-1)).toBeCloseTo(video - 1.5, 3);
  });

  it("lets play/pause and seeks from the player control the video", () => {
    const ctx = owned();
    ctx.player.getState().pause();
    expect(ctx.video.media.playing).toBe(false);
    expect(ctx.state.song.playing).toBe(false);
    ctx.player.getState().play();
    expect(ctx.video.media.playing).toBe(true);
    expect(ctx.state.song.playing).toBe(false); // the song's deck stays paused behind the video
    ctx.player.getState().seek(60);
    expect(ctx.video.media.base).toBeCloseTo(61.5);
  });

  it("tells the player when the person pauses or plays the video itself", () => {
    const ctx = owned();
    ctx.video.media.pause();
    ctx.handoff.event("paused-by-person");
    expect(ctx.player.getState().isPlaying).toBe(false);
    ctx.video.media.play();
    ctx.handoff.event("played-by-person");
    expect(ctx.player.getState().isPlaying).toBe(true);
  });

  it("maps the video's own mute button to the player's mute", () => {
    const ctx = owned();
    ctx.handoff.event("muted-by-person");
    expect(ctx.player.getState().muted).toBe(true);
    ctx.handoff.event("unmuted-by-person");
    expect(ctx.player.getState().muted).toBe(false);
  });

  it("goes back to the song: it starts muted at the matching moment, lines up, then crossfades in", () => {
    const ctx = owned();
    run(5000);
    const video = ctx.video.media.time();
    ctx.state.song.latencyMs = 30;
    ctx.handoff.close();
    expect(ctx.handoff.phase).toBe("returning");
    expect(ctx.state.owner).toBeNull();
    expect(ctx.state.songFade.level).toBe(0);
    expect(ctx.state.song.playing).toBe(true);
    // At the song's matching moment (the video's time minus the offset), a little ahead for the start.
    expect(ctx.state.song.base).toBeCloseTo(video - 1.5 + 0.05, 2);
    for (let i = 0; i < 400 && ctx.state.songFade.target !== 1; i += 1) run(10);
    expect(ctx.state.songFade).toMatchObject({ target: 1, seconds: HANDOFF_FADE_S });
    expect(ctx.state.video.target).toBe(0);
    const drift = ctx.state.song.time() - (ctx.video.media.time() - 1.5);
    expect(Math.abs(drift)).toBeLessThan(0.05);
    run(HANDOFF_FADE_S * 1000);
    expect(ctx.close).toHaveBeenCalledOnce();
    expect(ctx.state.songFade.level).toBe(1);
    expect(ctx.notPaused.every(Boolean)).toBe(true);
  });

  it("goes back to a paused song without playing it, at the matching moment", () => {
    const ctx = owned();
    run(2000);
    ctx.player.getState().pause();
    const video = ctx.video.media.time();
    ctx.handoff.close();
    expect(ctx.close).toHaveBeenCalledOnce();
    expect(ctx.state.song.playing).toBe(false);
    expect(ctx.state.log.at(-1)).toBe(`seekSong ${(video - 1.5).toFixed(2)}`);
    expect(ctx.state.songFade.level).toBe(1);
  });

  it("resumes a different version's song where it was when the video took over", () => {
    const ctx = owned({ link: { same_recording: false, sync_offset_ms: 0 } });
    const songAt = ctx.state.song.time();
    run(8000);
    ctx.handoff.close();
    expect(ctx.state.log.at(-1)).toBe(`playSong ${songAt.toFixed(2)}`);
    expect(ctx.state.song.time()).toBeCloseTo(songAt, 2);
    run(1000);
    expect(ctx.close).toHaveBeenCalledOnce();
  });

  it("brings the song back at once when the video breaks", () => {
    const ctx = owned();
    run(1000);
    ctx.handoff.close(true);
    expect(ctx.close).toHaveBeenCalledOnce();
    expect(ctx.state.song.playing).toBe(true);
    expect(ctx.state.songFade.target).toBe(1);
  });

  it("goes on with the queue at the video's end, without a gap when the person doesn't crossfade", () => {
    const ctx = owned();
    ctx.handoff.ended();
    expect(ctx.state.log).toContain("nextFromVideo 0");
    expect(selectCurrentEntry(ctx.player.getState())?.track.id).toBe("b");
    expect(ctx.player.getState().isPlaying).toBe(true);
    expect(ctx.close).toHaveBeenCalledOnce();
  });

  it("crossfades into the next song near the video's end with the person's crossfade", () => {
    const ctx = owned({ crossfade: 5 });
    ctx.state.nextBuffered = true;
    ctx.video.media.seek(170);
    run(100);
    ctx.handoff.event("time");
    expect(ctx.state.log).toContain("preloadNext");
    expect(ctx.handoff.phase).toBe("video");
    ctx.video.media.seek(196);
    run(100);
    ctx.handoff.event("time");
    const next = ctx.state.log.find((l) => l.startsWith("nextFromVideo"));
    const seconds = Number(next?.split(" ")[1]);
    expect(seconds).toBeGreaterThan(3.8);
    expect(seconds).toBeLessThan(4);
    expect(ctx.handoff.phase).toBe("ending");
    expect(ctx.state.video).toMatchObject({ target: 0, seconds });
    expect(selectCurrentEntry(ctx.player.getState())?.track.id).toBe("b");
    expect(ctx.close).not.toHaveBeenCalled();
    run(5000);
    expect(ctx.close).toHaveBeenCalledOnce();
  });

  it("plays the video again at its end with repeat one", () => {
    const ctx = owned();
    ctx.player.getState().setRepeat("one");
    ctx.handoff.ended();
    expect(ctx.close).not.toHaveBeenCalled();
    expect(ctx.video.media.base).toBe(1.5);
    expect(ctx.video.media.playing).toBe(true);
  });

  it("gives playback back when the queue moves on (next, a new queue)", () => {
    const ctx = owned();
    ctx.player.getState().next();
    expect(ctx.close).toHaveBeenCalledOnce();
    expect(ctx.state.owner).toBeNull();
    expect(ctx.state.song.playing).toBe(true);
  });

  it("hands the song back at once when the stage goes away", () => {
    const ctx = owned();
    run(1000);
    const video = ctx.video.media.time();
    ctx.handoff.dispose();
    expect(ctx.close).not.toHaveBeenCalled();
    expect(ctx.state.owner).toBeNull();
    expect(ctx.state.songFade.level).toBe(1);
    expect(ctx.state.log.at(-1)).toBe(`playSong ${(video - 1.5).toFixed(2)}`);
  });
});

describe("an embedded player (best effort)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    clock.now = 0;
    localStorage.clear();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("lines up with seeks only and accepts ~150 ms", () => {
    const ctx = setup();
    const yt = fakeSurface("embed");
    yt.media.latencyMs = 500;
    ctx.handoff.attach(yt.surface);
    yt.load();
    // It starts where its address said (the song's moment when opened), ~1 s behind by the time it plays.
    yt.media.seek(11.5);
    yt.media.play();
    run(1000);
    ctx.handoff.event("playing");
    for (let i = 0; i < 600 && ctx.handoff.phase !== "video"; i += 1) run(10);
    expect(ctx.handoff.phase).toBe("video");
    expect(yt.media.rate).toBe(1);
    const drift = yt.media.time() - (ctx.handoff.owner.position() + 1.5);
    expect(Math.abs(drift)).toBeLessThan(0.2);
  });
});
