/**
 * The receiving side of the live wire (contracts-live.md §6, §7, §9): a display (another screen of the person, signed
 * in) and an overlay (a page for streaming software, with its token).
 *
 * A display asks the tabs of its own browser first: when the player is here, frames come over the BroadcastChannel and
 * no socket is needed. Otherwise, after 700 ms, it connects to `/ws/visualizer`. Between two states the position moves on
 * by itself (`clock`), on the server's clock measured by round trip. When frames come late again and again (a slow way
 * keeps old frames in its buffers), it asks for fewer and goes back up once the way is quick again.
 */
import type { Clock } from "@/lib/visualizer/analysis/sources/types";
import { TabChannel, type ChannelFactory } from "./channel";
import { followClock } from "./clock";
import { readFrame, type FrameSink, type LiveFrame } from "./frames";
import {
  CLOSE,
  DEFAULT_STREAMS,
  MAX_HZ,
  VERSION,
  idOf,
  newId,
  readCommand,
  readFollowed,
  readPalette,
  readPreset,
  readSessions,
  readState,
  readStreams,
  readTrack,
  socketUrl,
  type Command,
  type Envelope,
  type FollowedSession,
  type Message,
  type PaletteInfo,
  type PresetInfo,
  type Report,
  type SessionInfo,
  type Stream,
  type WireState,
  type WireTrack,
} from "./protocol";
import { LiveSocket, browserTimers, type SocketFactory, type SocketStatus, type Timers } from "./socket";

export interface ReceiverSnapshot {
  /** `channel`: the player is in this browser; `socket`: over the server; `waiting`: tries again at `retryAt`. */
  link: "idle" | "connecting" | "channel" | "socket" | "waiting" | "stopped";
  /** The last close code and `bye` of the server, while waiting or stopped. */
  code: number | null;
  reason: string | null;
  retryAt: number | null;
  /** The player chosen; null: whatever plays. */
  following: string | null;
  /** The player followed now. */
  session: FollowedSession | null;
  sessions: SessionInfo[];
  /** Null: nothing plays, or it may not be shown (nobody says which). */
  state: WireState | null;
  track: WireTrack | null;
  preset: PresetInfo | null;
  palette: PaletteInfo | null;
  streams: Stream[];
  denied: Stream[];
  hz: number;
  /** Frames came late: fewer are asked for until the way is quick again. */
  slowed: boolean;
  /** The last `error` code of the server (`unknown_session` …). */
  error: string | null;
}

/** What the engine's `createFollowClock` takes (sources/remote.ts). */
export interface Playback {
  position: number;
  duration: number;
  playing: boolean;
  rate: number;
  trackId: string | null;
  at: number;
}

export interface Beat {
  p: number;
  at: number;
  bpm: number | null;
  confidence: number;
}

interface CommonOptions {
  /** Keep it (display: localStorage, overlay: sessionStorage): a reconnect is then the same receiver. */
  id?: string;
  streams?: Stream[];
  hz?: number;
  maxBytesPerS?: number;
  url?: string;
  socket?: SocketFactory;
  timers?: Timers;
  random?: () => number;
  wall?: () => number;
  perf?: () => number;
  online?: (listener: () => void) => () => void;
}

export interface DisplayLinkOptions extends CommonOptions {
  userId: string;
  name: string;
  session?: string | null;
  /** Null: no BroadcastChannel. */
  channel?: ChannelFactory | null;
}

export interface OverlayLinkOptions extends CommonOptions {
  /** `viz_…`, from the address's fragment: it goes in the first message, never in an address. */
  token: string;
}

export interface ReceiverLink {
  readonly id: string;
  start(): void;
  /** Closes for good (the page goes away). */
  stop(): void;
  /** Other streams or another rate (an overlay only less than its options say). */
  subscribe(streams: Stream[], hz?: number): void;
  report(report: Report): void;
  /** Frames go here, `createRemoteSource()` fits; `end` when they stop or another player is followed. */
  attach(sink: FrameSink): () => void;
  onChange(listener: (snapshot: ReceiverSnapshot) => void): () => void;
  onCommand(listener: (command: Command) => void): () => void;
  /** Beats for a receiver that has `beats` but no other stream of the music (instead of frames). */
  onBeat(listener: (beat: Beat) => void): () => void;
  snapshot(): ReceiverSnapshot;
  /** The followed player's position, moved on by itself: a `Clock` for the engine's hub. */
  readonly clock: Clock;
  /** The clock the states' `at` are on: the server's, or this browser's own while on the channel. */
  now(): number;
  playback(): Playback | null;
}

export interface DisplayLink extends ReceiverLink {
  follow(session: string | null): void;
  setName(name: string): void;
  /** What this display shows, for the list of displays (sent when it changes). */
  showing(info: { preset_ref: string | null; basis: string }): void;
}

export type OverlayLink = ReceiverLink;

/** The player in this browser has this long to answer before the socket is used. */
export const CHANNEL_WAIT_MS = 700;
/** A display says it's there this often on the channel … */
export const HELLO_EVERY_MS = 5000;
/** … and a player not heard of for this long is gone. */
const CHANNEL_TTL_MS = 12_000;
/** A frame made this long before arriving is late. */
export const LATE_MS = 1000;
/** Late for this long: ask for fewer. */
const SLOW_AFTER_MS = 3000;
/** Quick again for this long: ask for more. */
const QUICK_AFTER_MS = 30_000;
const PACES = [30, 15, 8, 4];
/** A count this much smaller: the player's page started again. */
const RESTART = 1000;

const finite = (x: unknown): x is number => typeof x === "number" && Number.isFinite(x);

function clampHz(hz: unknown): number {
  return finite(hz) ? Math.max(1, Math.min(MAX_HZ, Math.round(hz))) : MAX_HZ;
}

type Kind = { role: "display"; options: DisplayLinkOptions } | { role: "overlay"; options: OverlayLinkOptions };

function createReceiver(kind: Kind): DisplayLink {
  const options = kind.options;
  const wall = options.wall ?? Date.now;
  const perf = options.perf ?? (() => performance.now());
  const timers = options.timers ?? browserTimers;
  const id = idOf(options.id) ?? newId();
  const display = kind.role === "display" ? kind.options : null;
  const channel = display && display.channel !== null ? new TabChannel(display.userId, id, display.channel) : null;

  const sinks = new Set<FrameSink>();
  const changeListeners = new Set<(snapshot: ReceiverSnapshot) => void>();
  const commandListeners = new Set<(command: Command) => void>();
  const beatListeners = new Set<(beat: Beat) => void>();

  let name = display?.name.slice(0, 80) ?? "";
  let following = display ? idOf(display.session ?? null) : null;
  let asked = { streams: options.streams?.length ? [...new Set(options.streams)] : [...DEFAULT_STREAMS], hz: clampHz(options.hz ?? MAX_HZ) };
  let pace = asked.hz;
  let via: "none" | "channel" | "socket" = "none";
  /** The player tab in this browser while on the channel. */
  let local: { tab: string; session: string; heard: number } | null = null;
  let searchTimer: unknown = null;
  let helloTimer: unknown = null;
  let started = false;
  let stopped = false;
  let newest: { n: number; at: number } | null = null;
  let lateSince: number | null = null;
  let lastLate = -Infinity;
  let pacedAt = -Infinity;
  let shown = "";
  let lastEmitted = "";

  const snap: ReceiverSnapshot = {
    link: "idle",
    code: null,
    reason: null,
    retryAt: null,
    following,
    session: null,
    sessions: [],
    state: null,
    track: null,
    preset: null,
    palette: null,
    streams: [],
    denied: [],
    hz: 0,
    slowed: false,
    error: null,
  };

  const now = () => (via === "channel" ? wall() : socket.clock.now());
  const clock = followClock(now);

  const socket = new LiveSocket({
    url: options.url ?? (typeof location !== "undefined" ? socketUrl(location) : "ws://localhost/ws/visualizer"),
    signedIn: display !== null,
    socket: options.socket,
    timers,
    random: options.random,
    wall,
    online: options.online,
    hello: () => {
      if (kind.role === "overlay") return { type: "hello", version: VERSION, role: "overlay", id, token: kind.options.token };
      const hello: Record<string, unknown> = { type: "hello", version: VERSION, role: "display", id, name, session: following, streams: asked.streams, hz: pace };
      if (finite(options.maxBytesPerS)) hello.max_bytes_per_s = options.maxBytesPerS;
      return hello;
    },
    onOpen: (answer) => {
      granted(answer);
      if (kind.role === "overlay" && (options.streams?.length || options.hz)) subscribeNow();
    },
    onMessage: (message) => {
      if (via !== "channel") received(message, "socket");
    },
    onStatus: (status) => {
      if (via === "channel") return;
      if (status.phase === "open") via = "socket";
      describe(status);
      emit();
    },
  });

  function describe(status: SocketStatus): void {
    snap.code = status.code;
    snap.reason = status.reason;
    snap.retryAt = status.retryAt;
    snap.link = via === "channel" ? "channel" : status.phase === "open" ? "socket" : status.phase === "idle" ? (started ? "connecting" : "idle") : status.phase;
  }

  function emit(): void {
    snap.following = following;
    snap.slowed = via === "socket" && pace < asked.hz;
    const key = JSON.stringify(snap);
    if (key === lastEmitted) return;
    lastEmitted = key;
    const copy = { ...snap };
    for (const listener of [...changeListeners]) {
      try {
        listener(copy);
      } catch {
        // only a listener
      }
    }
  }

  function granted(answer: Message): void {
    snap.streams = readStreams(answer.streams);
    snap.denied = readStreams(answer.denied);
    snap.hz = finite(answer.hz) ? answer.hz : 0;
  }

  function endFrames(reason: string | null): void {
    newest = null;
    for (const sink of [...sinks]) {
      try {
        sink.end(reason);
      } catch {
        // only a sink
      }
    }
  }

  // -------------------------------------------------------------------------------------------------------------------
  // What comes in, either way

  function received(m: Message, from: "socket" | "channel"): void {
    switch (m.type) {
      case "sessions":
        snap.sessions = readSessions(m.items);
        break;
      case "session": {
        const next = readFollowed(m);
        if (next.session !== snap.session?.session) {
          endFrames(null);
          clock.set(null);
          snap.state = snap.track = null;
        }
        snap.session = next;
        break;
      }
      case "state": {
        const state = m.state === null ? null : readState(m.state);
        snap.state = state;
        snap.track = state ? readTrack(m.track) : null;
        clock.set(state);
        if (!state) endFrames(null);
        break;
      }
      case "preset":
        snap.preset = readPreset(m);
        break;
      case "palette":
        snap.palette = readPalette(m);
        break;
      case "frame":
        frame(m, from);
        return;
      case "beat":
        if (finite(m.p) && finite(m.at)) {
          const beat: Beat = { p: m.p, at: m.at, bpm: finite(m.bpm) ? m.bpm : null, confidence: finite(m.confidence) ? m.confidence : 0 };
          for (const listener of [...beatListeners]) {
            try {
              listener(beat);
            } catch {
              // only a listener
            }
          }
        }
        return;
      case "command": {
        const command = readCommand(m);
        if (command) obey(command);
        break;
      }
      case "overlay":
        if (m.action === "reload") obey({ action: "reload" });
        break;
      case "subscribed":
        granted(m);
        break;
      case "error":
        snap.error = typeof m.code === "string" ? m.code.slice(0, 40) : "error";
        break;
      default:
        return;
    }
    emit();
  }

  function obey(command: Command): void {
    // The server has done these already; they're remembered for the next hello.
    if (command.action === "follow") {
      following = command.session;
      snap.error = null;
    } else if (command.action === "name") name = command.name;
    for (const listener of [...commandListeners]) {
      try {
        listener(command);
      } catch {
        // only a listener
      }
    }
  }

  function frame(m: Message, from: "socket" | "channel"): void {
    const message: LiveFrame | null = readFrame(m);
    if (!message || !sinks.size) return;
    const at = message.at;
    if (newest) {
      const restarted = newest.n - message.n > RESTART;
      if (!restarted && message.n <= newest.n) return;
      if (!restarted && at !== undefined && at < newest.at - LATE_MS) return;
    }
    newest = { n: message.n, at: at ?? newest?.at ?? 0 };
    if (from === "socket" && at !== undefined) judge(at);
    const arrived = perf();
    for (const sink of [...sinks]) {
      try {
        sink.push(message, arrived);
      } catch {
        // only a sink
      }
    }
  }

  // -------------------------------------------------------------------------------------------------------------------
  // Fewer frames while they come late

  function judge(at: number): void {
    if (!socket.clock.ready) return;
    const t = wall();
    if (socket.clock.now() - at > LATE_MS) {
      lastLate = t;
      lateSince ??= t;
      if (t - lateSince >= SLOW_AFTER_MS && t - pacedAt >= SLOW_AFTER_MS * 2) setPace(PACES.find((p) => p < pace) ?? pace);
    } else {
      lateSince = null;
      if (pace < asked.hz && t - lastLate >= QUICK_AFTER_MS && t - pacedAt >= QUICK_AFTER_MS) setPace(Math.min(asked.hz, [...PACES].reverse().find((p) => p > pace) ?? asked.hz));
    }
  }

  function setPace(next: number): void {
    if (next === pace) return;
    pace = next;
    pacedAt = wall();
    lateSince = null;
    subscribeNow();
    emit();
  }

  function subscribeNow(): void {
    const message: Message = { type: "subscribe", streams: asked.streams, hz: pace };
    if (finite(options.maxBytesPerS)) message.max_bytes_per_s = options.maxBytesPerS;
    if (via === "channel" && local) channel?.post(local.tab, local.session, message);
    else socket.send(message);
  }

  // -------------------------------------------------------------------------------------------------------------------
  // The player in this browser

  function helloOnChannel(to: string | null = null): void {
    channel?.post(to, local?.session ?? following, { type: "hello", version: VERSION, role: "display", id, name, session: following, streams: asked.streams, hz: asked.hz });
  }

  function search(): void {
    if (!channel?.available || stopped) {
      toSocket();
      return;
    }
    helloOnChannel();
    if (searchTimer !== null) timers.clearTimeout(searchTimer);
    searchTimer = timers.setTimeout(() => {
      searchTimer = null;
      if (via !== "channel") toSocket();
    }, CHANNEL_WAIT_MS);
    armHello();
  }

  function armHello(): void {
    if (helloTimer !== null || stopped || !channel) return;
    helloTimer = timers.setTimeout(() => {
      helloTimer = null;
      if (via !== "channel") return;
      if (local && wall() - local.heard > CHANNEL_TTL_MS) {
        toSocket();
        return;
      }
      helloOnChannel(local?.tab ?? null);
      armHello();
    }, HELLO_EVERY_MS);
  }

  function toChannel(tab: string, session: string, playerName: string): void {
    const switching = via !== "channel";
    local = { tab, session, heard: wall() };
    if (!switching) return;
    via = "channel";
    if (searchTimer !== null) timers.clearTimeout(searchTimer);
    searchTimer = null;
    socket.stop();
    endFrames(null);
    clock.set(null);
    pace = asked.hz;
    snap.session = { session, name: playerName, device_type: "browser", live: true };
    snap.state = snap.track = null;
    snap.streams = [...asked.streams];
    snap.denied = [];
    snap.hz = asked.hz;
    snap.link = "channel";
    snap.code = snap.reason = snap.retryAt = null;
    // Said again to the player itself: it answers with what plays.
    helloOnChannel(tab);
    armHello();
    emit();
  }

  function toSocket(): void {
    if (stopped) return;
    if (via === "channel") {
      endFrames(null);
      clock.set(null);
      snap.state = snap.track = null;
    }
    // A player here that heard the hello forgets this display: it's on the socket now.
    channel?.post(local?.tab ?? null, local?.session ?? null, { type: "bye" });
    via = "none";
    local = null;
    socket.start();
    describe(socket.status());
    emit();
  }

  function heard(envelope: Envelope): void {
    if (stopped || !started) return;
    const { m, from } = envelope;
    if (m.type === "here") {
      const session = idOf(m.session);
      if (!session) return;
      const fits = following !== null ? following === session : m.playing === true;
      if (via === "channel" && local?.tab === from) {
        local.heard = wall();
        // Whatever plays: it stopped here, so the server knows better what plays now.
        if (!fits) toSocket();
      } else if (fits) toChannel(from, session, typeof m.name === "string" ? m.name.slice(0, 80) : "");
      return;
    }
    if (via !== "channel" || local?.tab !== from) return;
    local.heard = wall();
    if (m.type === "bye") {
      if (m.reason === "cut_off") {
        local = null;
        via = "none";
        endFrames(null);
        stopLink(CLOSE.CUT_OFF, "cut_off");
      } else toSocket();
      return;
    }
    received(m, "channel");
  }

  const unlisten = channel ? channel.listen(heard) : () => undefined;

  function stopLink(code: number | null, reason: string | null): void {
    if (searchTimer !== null) timers.clearTimeout(searchTimer);
    if (helloTimer !== null) timers.clearTimeout(helloTimer);
    searchTimer = helloTimer = null;
    socket.stop();
    snap.link = "stopped";
    snap.code = code;
    snap.reason = reason;
    snap.retryAt = null;
    emit();
  }

  const link: DisplayLink = {
    id,
    start() {
      if (stopped) return;
      started = true;
      snap.error = null;
      if (via === "channel") return;
      if (channel?.available) search();
      else toSocket();
    },
    stop() {
      if (stopped) return;
      if (via === "channel" && local) channel?.post(local.tab, local.session, { type: "bye" });
      stopLink(null, null);
      stopped = true;
      unlisten();
      channel?.close();
      socket.dispose();
      endFrames(null);
      sinks.clear();
      changeListeners.clear();
      commandListeners.clear();
      beatListeners.clear();
    },
    subscribe(streams, hz) {
      const slowed = pace < asked.hz;
      asked = { streams: streams.length ? [...new Set(streams)] : [...DEFAULT_STREAMS], hz: hz === undefined ? asked.hz : clampHz(hz) };
      pace = slowed ? Math.min(pace, asked.hz) : asked.hz;
      subscribeNow();
      emit();
    },
    report(report) {
      socket.send({ type: "report", ...report });
    },
    attach(sink) {
      sinks.add(sink);
      return () => {
        sinks.delete(sink);
      };
    },
    onChange(listener) {
      changeListeners.add(listener);
      try {
        listener({ ...snap });
      } catch {
        // only a listener
      }
      return () => {
        changeListeners.delete(listener);
      };
    },
    onCommand(listener) {
      commandListeners.add(listener);
      return () => {
        commandListeners.delete(listener);
      };
    },
    onBeat(listener) {
      beatListeners.add(listener);
      return () => {
        beatListeners.delete(listener);
      };
    },
    snapshot: () => ({ ...snap, following, slowed: via === "socket" && pace < asked.hz }),
    clock,
    now,
    playback() {
      const state = clock.state();
      return state ? { position: state.position, duration: state.duration, playing: state.playing, rate: state.rate, trackId: state.track_id, at: state.at } : null;
    },
    follow(session) {
      if (!display) return;
      following = idOf(session);
      snap.error = null;
      if (via === "channel") {
        if (following !== null && following !== local?.session) toSocket();
        else emit();
        return;
      }
      socket.send({ type: "follow", session: following });
      // Maybe the one chosen plays in this browser.
      if (channel?.available && started) helloOnChannel();
      emit();
    },
    setName(next) {
      name = next.slice(0, 80);
      if (via === "channel") helloOnChannel(local?.tab ?? null);
    },
    showing(info) {
      const key = `${info.preset_ref}|${info.basis}`;
      if (key === shown) return;
      if (socket.send({ type: "status", preset_ref: info.preset_ref, basis: info.basis })) shown = key;
    },
  };
  return link;
}

export function createDisplayLink(options: DisplayLinkOptions): DisplayLink {
  return createReceiver({ role: "display", options });
}

export function createOverlayLink(options: OverlayLinkOptions): OverlayLink {
  return createReceiver({ role: "overlay", options });
}
