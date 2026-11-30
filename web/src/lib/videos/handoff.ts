/**
 * Phase 32: the song keeps playing into its music video, and back.
 *
 * Opening the playing song's video doesn't pause the song. The video starts muted at the matching moment (the same
 * recording: the song's position plus the link's sync offset; a different version: from the start). Once it really
 * plays (its time moves with the clock and frames are shown, not just "canplay") and is within ~40 ms of the song
 * (a seek, then short speed nudges, put it there), the song crossfades into the video's sound and its deck pauses
 * silently. From then on the video owns playback: the player bar keeps saying "playing", its time follows the video,
 * and play/pause/seek control the video. Going back is the reverse: the song's deck starts muted at the video's moment,
 * lines up and fades in while the video fades out. At the video's end the queue goes on (crossfaded when the person
 * crossfades songs). If the video fails or stalls before it took over, the song simply keeps playing.
 *
 * Files in a <video> get the precise version; embedded YouTube players the best effort (they report their time a few
 * times a second and can't change speed smoothly). See `surfaces.ts` for both.
 */
import type { VideoLink } from "@/lib/api/types";
import { setMediaPlaybackState, setMediaPositionState } from "@/lib/player/media-session";
import { crossfadeStartAt, preloadLeadSeconds, shouldCrossfade } from "@/lib/player/sound";
import type { QueueEntry } from "@/lib/player/types";
import type { FadeShape, VideoEngine, VideoOutput, VideoOwner, VideoSound } from "@/lib/player/video-bridge";
import { selectCurrentEntry, type PlayerState } from "@/stores/player-store";
import type { HandoffPhase } from "@/stores/video-store";
import { videoStart } from "./videos";

// --- timing ------------------------------------------------------------------------------------------------------

/** The crossfade between the song and the video, either way. */
export const HANDOFF_FADE_S = 0.4;
/** A quick fade for giving up halfway (a stall, closing during the crossfade). */
export const QUICK_FADE_S = 0.15;
/** How close counts as in time: a <video> lines up precisely, an embedded player only roughly. */
export const FILE_TOLERANCE_S = 0.04;
export const EMBED_TOLERANCE_S = 0.15;
/** Further apart than this, a seek; closer, a short speed nudge. */
export const SEEK_ABOVE_S = 0.06;
/** The biggest speed nudge (±10 %), and how quickly a nudge closes the gap (the gap over this many seconds). */
export const MAX_NUDGE = 0.1;
export const NUDGE_HORIZON_S = 0.5;
/** Seeks tried before only nudging (or, for embedded players, accepting what there is). */
export const MAX_SEEKS = 4;
/** After this long playing without getting within the tolerance, anything within `SEEK_ABOVE_S` will do. */
export const SYNC_ACCEPT_AFTER_MS = 6000;
/** Going back: the song's deck must start within this, and gets this long to line up before the crossfade. */
export const RETURN_START_DEADLINE_MS = 4000;
export const RETURN_ALIGN_MS = 2000;
/** A pause this soon after unmuting is the browser refusing sound (no click on the page yet), not the person. */
export const BLOCKED_UNMUTE_MS = 300;
/** How long an embedded player gets to confirm it's no longer muted. */
export const AUDIBLE_CHECK_MS = 2500;
/** Frames counted but none shown while the time moves this long: taken as playing anyway. */
export const FRAMES_GRACE_MS = 1000;
const TICK_MS = 50;

/** Where the follower should be, by the leader's time: the video for the song's moment, or the song for the video's. */
export type Alignment = { kind: "in-time" } | { kind: "seek"; to: number } | { kind: "nudge"; rate: number };

export interface AlignOptions {
  /** How close counts as in time. */
  tolerance: number;
  /** Whether the follower can change speed smoothly (a <video> or an <audio> deck; not an embedded player). */
  canNudge: boolean;
  /** The follower's normal speed. */
  base: number;
  /** Seconds a seek takes to land: the seek aims that much further. */
  lead: number;
  /** Already nudging: it continues until well inside the tolerance (half of it), so it doesn't stop at the edge. */
  nudging?: boolean;
  /** Seeks left; with none, nudges (or, when it can't nudge, accepts). */
  seeksLeft?: number;
}

/**
 * What to do about a follower `drift` seconds off (positive: ahead) when it should be at `target` now: nothing, a seek
 * (landing `lead` later), or a speed nudge proportional to the gap, at most ±`MAX_NUDGE`.
 */
export function align(drift: number, target: number, o: AlignOptions): Alignment {
  const tolerance = o.nudging ? o.tolerance / 2 : o.tolerance;
  const gap = Math.abs(drift);
  if (gap <= tolerance) return { kind: "in-time" };
  const seeksLeft = o.seeksLeft ?? MAX_SEEKS;
  if (o.canNudge && (gap <= SEEK_ABOVE_S || seeksLeft <= 0)) {
    const k = Math.max(-MAX_NUDGE, Math.min(MAX_NUDGE, drift / NUDGE_HORIZON_S));
    return { kind: "nudge", rate: o.base * (1 - k) };
  }
  if (seeksLeft <= 0) return { kind: "in-time" };
  return { kind: "seek", to: Math.max(0, target + o.lead) };
}

/**
 * The crossfade's shape. Two copies of the same recording add up, so equal-gain (straight lines) keeps the level;
 * a different version is another signal, so equal-power (sine/cosine) avoids a dip in the middle. The engine fades
 * `start + (target − start) × shape(progress)`.
 */
export function fadeShape(sameRecording: boolean, direction: "in" | "out"): FadeShape | undefined {
  if (sameRecording) return undefined;
  return direction === "in" ? (p) => Math.sin((p * Math.PI) / 2) : (p) => 1 - Math.cos((p * Math.PI) / 2);
}

/** The levels at each 50 ms step of a crossfade from the song to the video (the engine's steps). */
export function crossfadeSteps(seconds: number, sameRecording: boolean, stepMs = TICK_MS): { song: number; video: number }[] {
  const steps = Math.max(1, Math.round((seconds * 1000) / stepMs));
  const into = fadeShape(sameRecording, "in");
  const out = fadeShape(sameRecording, "out");
  return Array.from({ length: steps }, (_, i) => {
    const p = (i + 1) / steps;
    return { song: 1 - (out ? out(p) : p), video: into ? into(p) : p };
  });
}

/** The song's moment for a moment of the video: the same recording maps back through the offset; else null. */
export function songMoment(link: Pick<VideoLink, "same_recording" | "sync_offset_ms">, videoSeconds: number): number | null {
  if (!link.same_recording) return null;
  return Math.max(0, videoSeconds - link.sync_offset_ms / 1000);
}

/**
 * Where the song resumes when the video hands back: the matching moment for the same recording; for a different
 * version, where the song was when the video took over (the default; "next" goes on with the queue instead).
 */
export function resumeMoment(link: Pick<VideoLink, "same_recording" | "sync_offset_ms">, videoSeconds: number | null, songAtHandoff: number | null): number | null {
  if (link.same_recording) return videoSeconds === null ? null : songMoment(link, videoSeconds);
  return songAtHandoff;
}

/**
 * Tells when media really plays: its time moves forward roughly with the clock on `needed` readings in a row. A
 * "canplay" or "playing" event alone isn't enough (the first frames may still be on their way).
 */
export class PlaybackProbe {
  private last: { seconds: number; at: number } | null = null;
  private streak = 0;

  constructor(private readonly needed = 2) {}

  reset(): void {
    this.last = null;
    this.streak = 0;
  }

  /** A reading of the media's time `seconds`, as of the clock moment `at` (ms). True once it really plays. */
  add(seconds: number, at: number, rate = 1): boolean {
    const last = this.last;
    if (last && at === last.at) return this.streak >= this.needed;
    this.last = { seconds, at };
    if (!last) return false;
    const moved = seconds - last.seconds;
    const expected = ((at - last.at) / 1000) * rate;
    const withClock = moved > 0 && moved >= expected * 0.4 && moved <= expected * 2.5 + 0.05;
    this.streak = withClock ? this.streak + 1 : 0;
    return this.streak >= this.needed;
  }
}

// --- surfaces ----------------------------------------------------------------------------------------------------

/** What a surface tells the handoff: its own events, and what the person did on the video's own controls. */
export type SurfaceEvent =
  | "metadata"
  | "playing"
  | "waiting"
  | "time"
  | "seeked"
  | "ended"
  | "paused-by-person"
  | "played-by-person"
  | "seeked-by-person"
  | "muted-by-person"
  | "unmuted-by-person";

/** A video the handoff can drive: a <video> element or an embedded player (see surfaces.ts). */
export interface VideoSurface {
  /** "file": a <video> (precise: seeks land where asked, speed can be nudged); "embed": an embedded player. */
  kind: "file" | "embed";
  output: VideoOutput;
  /** The video's time and the clock moment (ms) it was read at (an embedded player's last report), or null. */
  sample(): { seconds: number; at: number } | null;
  duration(): number | null;
  paused(): boolean;
  /** Frames shown so far (file videos where the browser counts them), or null when that can't be told. */
  framesPresented(): number | null;
  play(): void;
  pause(): void;
  seek(seconds: number): void;
  /** File videos: the playback speed (nudges, and the speed menu). */
  setRate?(rate: number): void;
  /** Embedded players: whether the player says it's audible (false: still muted after being asked); null: unknown. */
  audible?(): boolean | null;
}

// --- the handoff -------------------------------------------------------------------------------------------------

export interface HandoffDeps {
  engine: VideoEngine;
  player: { getState(): PlayerState; subscribe(listener: (state: PlayerState, previous: PlayerState) => void): () => void };
  /** The person's crossfade between songs, in seconds (0: none). */
  crossfadeSeconds(): number;
  /** The sleep timer stops after the current song. */
  sleepAfterTrack(): boolean;
  setPhase(phase: HandoffPhase | null): void;
  /** The video is done (back to the song, or the queue moved on): close it. */
  close(): void;
  now?(): number;
}

export interface HandoffOptions {
  link: Pick<VideoLink, "same_recording" | "sync_offset_ms">;
  /** The queue entry the video belongs to. */
  uid: string;
}

/** The entry that plays after the current one ends (as the engine sees it; null for repeat-one or the queue's end). */
function upcoming(state: PlayerState): QueueEntry | null {
  const { queue, index, repeat } = state;
  if (index < 0 || repeat === "one") return null;
  if (index < queue.length - 1) return queue[index + 1];
  if (repeat === "all" && queue.length > 1) return queue[0];
  return null;
}

const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), max);

/** One handoff between the playing song and its video, from opening the video until it's closed. */
export class VideoHandoff {
  phase: HandoffPhase = "loading";
  readonly owner: VideoOwner;
  private readonly same: boolean;
  private readonly offsetS: number;
  private readonly now: () => number;
  private readonly timer: ReturnType<typeof setInterval>;
  private readonly unsubscribe: () => void;
  private readonly probe = new PlaybackProbe();
  private surface: VideoSurface | null = null;
  private sound: VideoSound | null = null;
  private done = false;
  /** This handoff is the engine's video owner. */
  private owning = false;
  private phaseSince: number;
  /** The song was playing at some point (else the video took over from a paused song). */
  private songWasPlaying: boolean;
  private framesAtReset: number | null = null;
  private movingSince: number | null = null;
  private reallySince: number | null = null;
  private seeksLeft = MAX_SEEKS;
  private justSeeked = false;
  private nudging = false;
  /** Seconds a seek takes to land, learnt from each seek: the video's, and the song deck's. */
  private videoLead: number;
  private songLead = 0.05;
  /** The video's start lands this much after the song's moment when the metadata arrives (it takes time to start). */
  private startLead = 0.05;
  /** The person's speed: the video's normal speed (the song's at first, so they line up). */
  private rate: number;
  private videoRate: number;
  private songAtHandoff: number | null = null;
  private lastVideo: number | null = null;
  /** The video is muted (it starts so, which browsers always let play); unmuted, its level keeps it silent. */
  private held = true;
  private unmutedAt: number | null = null;
  /** The browser refused sound (no click yet): the person's own unmute or play on the video takes over. */
  private unmuteBlocked = false;
  private audibleChecked = false;
  private stalled = false;
  private preloaded = false;
  private fadingBack = false;
  /** A new copy of the owning video (another quality) is starting: it comes in once it plays. */
  private rejoining = false;

  constructor(
    private readonly deps: HandoffDeps,
    private readonly options: HandoffOptions,
  ) {
    this.now = deps.now ?? (() => performance.now());
    this.same = options.link.same_recording;
    this.offsetS = options.link.sync_offset_ms / 1000;
    this.phaseSince = this.now();
    this.rate = deps.engine.song().rate;
    this.videoRate = this.rate;
    this.videoLead = 0.03;
    this.songWasPlaying = deps.player.getState().isPlaying;
    this.owner = {
      position: () => this.songPosition(),
      playing: () => Boolean(this.surface && !this.surface.paused()),
      released: () => {
        this.owning = false;
        this.end("track");
      },
    };
    this.timer = setInterval(() => this.tick(), TICK_MS);
    this.unsubscribe = deps.player.subscribe((state, previous) => this.onPlayer(state, previous));
    deps.setPhase(this.phase);
  }

  // --- the stage's calls ---

  /** A video element or embedded player to drive (again, after a quality change). */
  attach(surface: VideoSurface): void {
    if (this.done) return;
    this.dropSurface();
    this.surface = surface;
    this.sound = this.deps.engine.connectVideo(surface.output);
    this.held = true;
    this.resetProbe();
    this.stalled = false;
    if (surface.kind === "embed") this.videoLead = 0.5;
    surface.setRate?.(this.rate);
    this.videoRate = this.rate;
    if (this.phase === "video") {
      this.rejoining = true;
      if (!this.deps.player.getState().isPlaying) surface.pause();
    }
    if (surface.sample() !== null) this.onMetadata();
  }

  detach(surface: VideoSurface): void {
    if (this.surface !== surface || this.done) return;
    switch (this.phase) {
      case "fading":
        this.abortFade();
        break;
      case "returning":
        this.finishReturn();
        return;
      case "ending":
        this.end("done");
        return;
      default:
        break;
    }
    this.dropSurface();
    if (this.phase === "syncing") this.setPhase("loading");
    if (this.phase === "video") this.deps.player.getState().setStatus("buffering");
  }

  event(event: SurfaceEvent): void {
    if (this.done || !this.surface) return;
    const player = this.deps.player.getState();
    switch (event) {
      case "metadata":
        return this.onMetadata();
      case "playing":
        this.stalled = false;
        this.resetProbe();
        if (this.phase === "video") player.setStatus("ready");
        return;
      case "waiting":
        return this.onWaiting();
      case "seeked":
        this.resetProbe();
        return;
      case "time":
        return this.onTime();
      case "ended":
        return this.ended();
      case "paused-by-person":
        return this.onPersonPause();
      case "played-by-person":
        return this.onPersonPlay();
      case "seeked-by-person":
        if (this.phase === "loading" || this.phase === "syncing") this.takeOverNow();
        return;
      case "muted-by-person":
        if (this.phase === "video" && !player.muted) player.toggleMute();
        return;
      case "unmuted-by-person":
        if (this.phase === "loading" || this.phase === "syncing") {
          if (player.muted) player.toggleMute();
          this.takeOverNow();
        } else if (this.phase === "video" && player.muted) player.toggleMute();
        return;
    }
  }

  /** The person's speed for the video (the stage's speed menu). */
  setSpeed(rate: number): void {
    this.rate = rate;
    if (!this.nudging) {
      this.surface?.setRate?.(rate);
      this.videoRate = rate;
    }
  }

  /** Back to the song ("Back to audio", Esc, the toggle, or the video failed). */
  close(failed = false): void {
    if (this.done) return;
    switch (this.phase) {
      case "loading":
      case "syncing":
        return this.end("cancel");
      case "fading":
        this.songBack();
        return this.end("cancel");
      case "video":
        return this.handBack(failed);
      case "returning":
        return this.finishReturn();
      case "ending":
        return this.end("done");
    }
  }

  /** The video reached its end. */
  ended(): void {
    if (this.done) return;
    switch (this.phase) {
      case "loading":
      case "syncing":
        // Over before it took over (a very short video): the song never stopped.
        return this.end("cancel");
      case "fading":
        this.completeFade();
        return this.videoFinished();
      case "video":
        return this.videoFinished();
      case "returning":
        return this.finishReturn();
      case "ending":
        return this.end("done");
    }
  }

  /** The stage went away (or another video replaced this one): the song takes over again at once. */
  dispose(): void {
    if (this.done) return;
    const { engine } = this.deps;
    if (this.phase === "fading" || this.phase === "video") {
      const at = this.phase === "video" ? resumeMoment(this.options.link, this.videoNow(), this.songAtHandoff) : null;
      this.own(false);
      engine.fadeSong(1, 0);
      if (this.deps.player.getState().isPlaying) engine.playSong(at);
      else if (at !== null) engine.seekSong(at);
    } else if (this.phase === "returning") {
      engine.nudgeSong(null);
      engine.fadeSong(1, 0);
    }
    this.end("dispose");
  }

  // --- the player store ---

  private onPlayer(state: PlayerState, previous: PlayerState): void {
    if (this.done) return;
    if (this.phase === "ending") {
      // The next song plays; pausing it stops the fading video too.
      if (!state.isPlaying) this.end("done");
      return;
    }
    if (selectCurrentEntry(state)?.uid !== this.options.uid) return this.end("track");
    if (state.isPlaying !== previous.isPlaying) this.onPlayingChanged(state.isPlaying);
    if (state.seekRequest && state.seekRequest !== previous.seekRequest) this.onSeek(state.seekRequest.time);
  }

  private onPlayingChanged(playing: boolean): void {
    if (playing) this.songWasPlaying = true;
    switch (this.phase) {
      case "loading":
      case "syncing":
        // The engine plays or pauses the song; the muted video follows and lines up again.
        if (playing) {
          this.resetProbe();
          this.surface?.play();
        } else {
          this.endNudge();
          this.surface?.pause();
        }
        return;
      case "fading":
        if (!playing) {
          this.completeFade();
          this.surface?.pause();
        }
        return;
      case "video":
        if (playing) this.surface?.play();
        else this.surface?.pause();
        setMediaPlaybackState(playing ? "playing" : "paused");
        return;
      case "returning":
        if (!playing) this.finishReturn();
        return;
      default:
        return;
    }
  }

  private onSeek(seconds: number): void {
    switch (this.phase) {
      case "loading":
      case "syncing":
        // The song moved: line the video up again from scratch.
        this.resetProbe();
        this.seeksLeft = MAX_SEEKS;
        this.reallySince = null;
        return;
      case "fading":
        this.completeFade();
        this.seekVideo(seconds);
        return;
      case "video":
        this.seekVideo(seconds);
        return;
      case "returning":
        this.finishReturn();
        return;
      default:
        return;
    }
  }

  private seekVideo(songSeconds: number): void {
    const to = this.same ? videoStart(songSeconds, this.options.link).seconds : songSeconds;
    this.lastVideo = to;
    this.surface?.seek(to);
  }

  // --- surface events ---

  private onMetadata(): void {
    const surface = this.surface;
    if (!surface) return;
    let at: number | null = null;
    if (this.phase === "video" || this.rejoining) at = this.lastVideo;
    else if (this.same) {
      const song = this.deps.engine.song();
      const playing = this.deps.player.getState().isPlaying && !song.paused;
      at = videoStart(song.position + (playing ? this.startLead * song.rate : 0), this.options.link).seconds;
    }
    if (at !== null && at > 0) surface.seek(at);
  }

  private onWaiting(): void {
    this.stalled = true;
    switch (this.phase) {
      case "loading":
      case "syncing":
        this.resetProbe();
        this.endNudge();
        return;
      case "fading":
        // Stalled halfway: the song carries on, and the video tries again once it plays.
        this.abortFade();
        return;
      case "video":
        this.deps.player.getState().setStatus("buffering");
        return;
      default:
        return;
    }
  }

  private onTime(): void {
    const v = this.videoNow();
    if (v !== null) this.lastVideo = v;
    if (this.phase === "video" || this.phase === "fading") this.publish();
    if (this.phase === "video") this.checkEnd();
  }

  private onPersonPause(): void {
    const player = this.deps.player.getState();
    switch (this.phase) {
      case "loading":
      case "syncing":
        if (this.unmuteRefused()) return;
        // Pausing the video pauses the song too.
        player.pause();
        return;
      case "fading":
        if (this.unmuteRefused()) {
          this.abortFade();
          return;
        }
        this.completeFade();
        player.pause();
        return;
      case "video":
        player.pause();
        setMediaPlaybackState("paused");
        return;
      default:
        return;
    }
  }

  private onPersonPlay(): void {
    const player = this.deps.player.getState();
    switch (this.phase) {
      case "loading":
      case "syncing":
        this.takeOverNow();
        return;
      case "video":
        if (!player.isPlaying) player.setPlaying(true);
        setMediaPlaybackState("playing");
        return;
      default:
        return;
    }
  }

  // --- lining up and handing over ---

  private tick(): void {
    if (this.done || !this.surface) return;
    if (this.phase === "loading" || this.phase === "syncing") this.syncTick(this.surface);
    else if (this.phase === "returning") this.returnTick();
    else if (this.phase === "video") this.ownedTick(this.surface);
  }

  private syncTick(surface: VideoSurface): void {
    if (!this.reallyPlaying(surface)) return;
    if (this.phase === "loading") this.setPhase("syncing");
    const now = this.now();
    if (this.unmuteBlocked) return;
    if (this.held) {
      // Unmuted as soon as it plays, still silent (its level is 0): browsers clock a muted video apart from the
      // sound output (Chrome reports it ~40 ms off), so it's lined up the way it will be heard.
      this.release();
      this.resetProbe();
      return;
    }
    if (surface.audible?.() === false) {
      // An embedded player that hasn't said it's unmuted yet; one that stays muted never takes over on its own.
      if (this.unmutedAt !== null && now - this.unmutedAt > AUDIBLE_CHECK_MS) {
        this.unmuteBlocked = true;
        this.hold();
      }
      return;
    }
    this.reallySince ??= now;
    const player = this.deps.player.getState();
    const song = this.deps.engine.song();
    if (!player.isPlaying) {
      // Opened while the song was paused: the video simply starts (the person's own click opened it).
      if (!this.songWasPlaying) this.startFade(false);
      return;
    }
    if (song.paused || !song.ready) return;
    if (!this.same) return this.startFade(true);
    const v = this.videoNow();
    if (v === null) return;
    const target = videoStart(song.position, this.options.link).seconds;
    const drift = v - target;
    if (this.justSeeked) {
      this.videoLead = clamp(this.videoLead - drift, 0, 2);
      this.justSeeked = false;
    }
    const exact = surface.kind === "file" ? FILE_TOLERANCE_S : EMBED_TOLERANCE_S;
    const late = now - this.reallySince > SYNC_ACCEPT_AFTER_MS;
    const decision = align(drift, target, {
      tolerance: late ? Math.max(exact, SEEK_ABOVE_S) : exact,
      canNudge: Boolean(surface.setRate),
      base: this.rate,
      lead: this.videoLead * this.rate,
      nudging: this.nudging,
      seeksLeft: this.seeksLeft,
    });
    if (decision.kind === "in-time") return this.startFade(true);
    if (decision.kind === "nudge") {
      this.nudging = true;
      this.videoRate = decision.rate;
      surface.setRate?.(decision.rate);
      return;
    }
    this.endNudge();
    this.seeksLeft -= 1;
    this.justSeeked = true;
    this.resetProbe();
    surface.seek(decision.to);
  }

  /** The person did something on the video before it took over (play, unmute, seek): it takes over now. */
  private takeOverNow(): void {
    if (this.phase !== "loading" && this.phase !== "syncing") return;
    this.unmuteBlocked = false;
    const song = this.deps.engine.song();
    this.startFade(this.deps.player.getState().isPlaying && !song.paused);
  }

  private startFade(withSong: boolean): void {
    const { engine } = this.deps;
    const player = this.deps.player.getState();
    this.endNudge();
    this.setPhase("fading");
    this.own(true);
    // The owner is set first, so the engine leaves the song's deck alone when the player says "playing".
    if (!player.isPlaying) player.setPlaying(true);
    if (this.surface?.paused()) this.surface.play();
    if (this.held) this.release();
    this.sound?.fade(1, HANDOFF_FADE_S, fadeShape(this.same, "in"), () => this.completeFade());
    engine.fadeSong(0, withSong ? HANDOFF_FADE_S : 0, fadeShape(this.same, "out"));
  }

  private completeFade(): void {
    if (this.phase !== "fading") return;
    const { engine } = this.deps;
    engine.fadeSong(0, 0);
    engine.pauseSong();
    this.songAtHandoff = engine.song().position;
    this.sound?.fade(1, 0);
    this.setPhase("video");
    this.publish();
    this.deps.player.getState().setStatus(this.stalled ? "buffering" : "ready");
    setMediaPlaybackState(this.surface?.paused() ? "paused" : "playing");
  }

  /** Gives up a crossfade halfway: the song comes back to full and keeps playing; the video goes quiet again. */
  private abortFade(): void {
    this.songBack();
    this.sound?.fade(0, QUICK_FADE_S);
    this.setPhase("syncing");
    this.resetProbe();
    this.reallySince = null;
  }

  private ownedTick(surface: VideoSurface): void {
    if (this.rejoining && this.reallyPlaying(surface)) {
      // The new copy plays: bring its sound in.
      this.rejoining = false;
      this.release();
      this.sound?.fade(1, QUICK_FADE_S);
    }
    if (surface.audible && !this.audibleChecked && this.unmutedAt !== null && this.now() - this.unmutedAt > AUDIBLE_CHECK_MS) {
      this.audibleChecked = true;
      if (surface.audible() === false && !this.deps.player.getState().muted) this.backToMuted();
    }
  }

  /** The embedded player stayed muted: the song comes back at once and the video plays on muted beside it. */
  private backToMuted(): void {
    const { engine } = this.deps;
    const at = resumeMoment(this.options.link, this.videoNow(), this.songAtHandoff);
    this.own(false);
    engine.fadeSong(0, 0);
    engine.playSong(at);
    engine.fadeSong(1, QUICK_FADE_S);
    this.sound?.fade(0, 0);
    this.hold();
    this.unmuteBlocked = true;
    this.setPhase("syncing");
    this.resetProbe();
  }

  /** Mirrors the video into the player: its time (as the song's for the same recording), Media Session, listening. */
  private publish(): void {
    const v = this.videoNow();
    if (v === null) return;
    this.lastVideo = v;
    const player = this.deps.player.getState();
    const position = this.songPosition();
    const duration = this.same ? undefined : (this.surface?.duration() ?? undefined);
    player.setProgress(position, duration);
    setMediaPositionState(duration ?? player.duration, position, this.rate);
    if (this.same && this.surface && !this.surface.paused() && this.phase === "video") this.deps.engine.reportProgress(position);
  }

  /** Near the end: buffer the next song, and crossfade into it when the person crossfades songs. */
  private checkEnd(): void {
    const surface = this.surface;
    const duration = surface?.duration();
    const v = this.videoNow();
    if (!surface || !duration || v === null || surface.paused()) return;
    const state = this.deps.player.getState();
    const current = selectCurrentEntry(state);
    const next = upcoming(state);
    if (!current || !next) return;
    const crossfade = this.deps.crossfadeSeconds();
    const remaining = duration - v;
    if (!this.preloaded && remaining <= preloadLeadSeconds(crossfade)) {
      this.preloaded = true;
      this.deps.engine.preloadNext();
    }
    if (this.deps.sleepAfterTrack() || !shouldCrossfade(crossfade, current.track, next.track)) return;
    const startAt = crossfadeStartAt(duration, crossfade);
    if (startAt === null || v < startAt) return;
    const seconds = Math.min(crossfade, Math.max(0.5, remaining));
    // "ending" first: the queue moves on inside nextFromVideo, and that track change is this handoff's own.
    this.phase = "ending";
    if (!this.deps.engine.nextFromVideo(seconds)) {
      this.phase = "video"; // not buffered yet: again on the next update, or gapless at the end
      return;
    }
    this.owning = false; // the engine took playback back for the next song
    this.setPhase("ending");
    const sound = this.sound;
    if (sound) sound.fade(0, seconds, undefined, () => this.end("done"));
    else this.end("done");
  }

  /** The video ended while it owned playback: on with the queue (or the video again for repeat). */
  private videoFinished(): void {
    const state = this.deps.player.getState();
    if (!upcoming(state) && state.repeat !== "off" && !this.deps.sleepAfterTrack()) {
      this.seekVideo(0);
      this.surface?.play();
      return;
    }
    this.setPhase("ending");
    this.deps.engine.nextFromVideo(0);
    this.owning = false;
    this.end("done");
  }

  private handBack(failed: boolean): void {
    const { engine } = this.deps;
    const player = this.deps.player.getState();
    const at = resumeMoment(this.options.link, this.videoNow(), this.songAtHandoff);
    this.own(false);
    if (!player.isPlaying) {
      // Paused: the song waits at the matching moment.
      engine.fadeSong(1, 0);
      if (at !== null) engine.seekSong(at);
      return this.end("done");
    }
    if (failed || this.stalled || !this.surface || !this.sound) {
      // Nothing to fade from: the song comes back at once.
      engine.fadeSong(0, 0);
      engine.playSong(at);
      engine.fadeSong(1, QUICK_FADE_S);
      return this.end("done");
    }
    this.setPhase("returning");
    this.resetProbe();
    this.reallySince = null;
    this.seeksLeft = MAX_SEEKS;
    this.justSeeked = this.same;
    engine.fadeSong(0, 0);
    engine.playSong(at === null ? null : at + (this.same ? this.songLead * this.rate : 0));
  }

  private returnTick(): void {
    if (this.fadingBack) return;
    const { engine } = this.deps;
    const now = this.now();
    if (this.reallySince === null && now - this.phaseSince > RETURN_START_DEADLINE_MS) return this.finishReturn();
    const song = engine.song();
    if (song.paused || !song.ready || !this.probe.add(song.position, now, song.rate)) return;
    this.reallySince ??= now;
    const surface = this.surface;
    const v = this.videoNow();
    if (!this.same || !surface || surface.paused() || v === null) return this.crossBack();
    const target = Math.max(0, v - this.offsetS);
    const drift = song.position - target;
    if (this.justSeeked) {
      this.songLead = clamp(this.songLead - drift, 0, 1);
      this.justSeeked = false;
    }
    if (now - this.reallySince > RETURN_ALIGN_MS) return this.crossBack();
    const decision = align(drift, target, {
      tolerance: surface.kind === "file" ? FILE_TOLERANCE_S : EMBED_TOLERANCE_S,
      canNudge: true,
      base: song.rate,
      lead: this.songLead * song.rate,
      nudging: this.nudging,
      seeksLeft: this.seeksLeft,
    });
    if (decision.kind === "in-time") return this.crossBack();
    if (decision.kind === "nudge") {
      this.nudging = true;
      engine.nudgeSong(decision.rate);
      return;
    }
    this.nudging = false;
    engine.nudgeSong(null);
    this.seeksLeft -= 1;
    this.justSeeked = true;
    this.probe.reset();
    engine.seekSong(decision.to);
  }

  private crossBack(): void {
    const { engine } = this.deps;
    this.fadingBack = true;
    this.nudging = false;
    engine.nudgeSong(null);
    engine.fadeSong(1, HANDOFF_FADE_S, fadeShape(this.same, "in"));
    const sound = this.sound;
    if (sound) sound.fade(0, HANDOFF_FADE_S, fadeShape(this.same, "out"), () => this.end("done"));
    else this.end("done");
  }

  /** Going back is cut short (paused, moved, closed again, or the song took too long): the song at full level now. */
  private finishReturn(): void {
    const { engine } = this.deps;
    engine.nudgeSong(null);
    engine.fadeSong(1, 0);
    this.end("done");
  }

  // --- helpers ---

  /**
   * Really playing: time moving with the clock, and frames shown when the browser counts them (or the time has kept
   * moving for `FRAMES_GRACE_MS` without a count: a browser that decodes without telling).
   */
  private reallyPlaying(surface: VideoSurface): boolean {
    const sample = surface.sample();
    if (!sample || surface.paused()) return false;
    const moving = this.probe.add(sample.seconds, sample.at, this.videoRate);
    if (!moving) return false;
    const frames = surface.framesPresented();
    if (frames === null) return true;
    const now = this.now();
    this.movingSince ??= now;
    if (this.framesAtReset === null) this.framesAtReset = frames;
    return frames - this.framesAtReset >= 2 || now - this.movingSince >= FRAMES_GRACE_MS;
  }

  private resetProbe(): void {
    this.probe.reset();
    this.framesAtReset = null;
    this.movingSince = null;
  }

  private endNudge(): void {
    if (!this.nudging) return;
    this.nudging = false;
    this.videoRate = this.rate;
    this.surface?.setRate?.(this.rate);
  }

  /** The video's time now: read from a <video>, carried forward from an embedded player's last report. */
  private videoNow(): number | null {
    const surface = this.surface;
    const sample = surface?.sample();
    if (!surface || !sample) return this.lastVideo;
    if (surface.paused()) return sample.seconds;
    return sample.seconds + ((this.now() - sample.at) / 1000) * this.videoRate;
  }

  /** Seconds into the song the video is at: the same recording maps through the offset; another version is its own. */
  private songPosition(): number {
    const v = this.videoNow() ?? 0;
    if (!this.same) return v;
    const duration = this.deps.player.getState().duration;
    const position = Math.max(0, v - this.offsetS);
    return duration > 0 ? Math.min(position, duration) : position;
  }

  /** Gives up the crossfade's start: the song (still playing, or started if the video took over a paused one) at full. */
  private songBack(): void {
    const { engine } = this.deps;
    this.own(false);
    engine.fadeSong(1, QUICK_FADE_S);
    if (this.deps.player.getState().isPlaying && engine.song().paused) engine.playSong(null);
  }

  /** Unmutes the video (at whatever level it has: 0 until the crossfade). */
  private release(): void {
    this.held = false;
    this.unmutedAt = this.now();
    this.audibleChecked = false;
    this.sound?.hold(false);
  }

  /** Mutes it again: the browser refused its sound, or an embedded player kept itself muted. */
  private hold(): void {
    this.held = true;
    this.sound?.hold(true);
  }

  /**
   * A pause right after unmuting is the browser refusing sound (no click on the page yet), not the person: the song
   * carries on, the video plays on muted, and the person's own unmute or play on the video takes over.
   */
  private unmuteRefused(): boolean {
    if (this.unmutedAt === null || this.now() - this.unmutedAt >= BLOCKED_UNMUTE_MS) return false;
    this.unmuteBlocked = true;
    this.hold();
    this.surface?.play();
    return true;
  }

  /** Takes playback from the song (the engine leaves its deck to the video) or gives it back. */
  private own(on: boolean): void {
    if (on === this.owning) return;
    this.owning = on;
    this.deps.engine.setOwner(on ? this.owner : null);
  }

  private setPhase(phase: HandoffPhase): void {
    this.phase = phase;
    this.phaseSince = this.now();
    this.deps.setPhase(phase);
  }

  private dropSurface(): void {
    this.sound?.disconnect();
    this.sound = null;
    this.surface = null;
  }

  private end(reason: "track" | "done" | "cancel" | "dispose"): void {
    if (this.done) return;
    this.done = true;
    clearInterval(this.timer);
    this.unsubscribe();
    // After a track change the engine already took playback back (and may belong to the next video soon).
    if (reason !== "track") this.own(false);
    this.dropSurface();
    this.deps.setPhase(null);
    if (reason !== "dispose") this.deps.close();
  }
}
