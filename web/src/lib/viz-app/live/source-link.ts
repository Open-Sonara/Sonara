/**
 * The player's side of the live wire (contracts-live.md §4, §5, §9): what plays here goes to whoever follows this device,
 * over `/ws/visualizer` and to displays in this browser.
 *
 * Playback comes first. This only reads the player's clock and the analysis hub; it never touches a media element, and
 * every call into it from the player's code is caught. It opens its socket only when asked (`wake()`: the doorbell heard
 * that somebody follows), sends only the streams and the rate that are wanted, and lets go 60 s after the last receiver.
 * Frames are timed by a worker (`./timer.ts`), so a hidden tab keeps sending.
 */
import type { AnalysisFrame, Basis } from "@/lib/visualizer/analysis/frame";
import type { AnalysisNeeds, Clock } from "@/lib/visualizer/analysis/sources/types";
import { TabChannel, type ChannelFactory } from "./channel";
import { channelFrame, frameStreams, socketFrame, wantsFrames } from "./frames";
import {
  ANALYSIS_STREAMS,
  MAX_HZ,
  VERSION,
  WHY_CODES,
  idOf,
  newId,
  readStreams,
  socketUrl,
  type Controls,
  type Envelope,
  type Message,
  type Mode,
  type PerformanceInfo,
  type Report,
  type Stream,
  type WhyCode,
  type WireState,
  type WireTrack,
} from "./protocol";
import { LiveSocket, browserTimers, type SocketFactory, type SocketStatus, type Timers } from "./socket";
import { createTicker, type Ticker, type TickerEnv } from "./timer";

/** What the link needs of the engine's `AnalysisHub`. */
export interface HubLike {
  subscribe(needs: AnalysisNeeds): { setNeeds(needs: AnalysisNeeds): void; stop(): void };
  frame(now: number): AnalysisFrame;
  status(): { source: string | null; basis: Basis; silent: boolean; code?: string | null };
  /** Paused and faded out: frames wouldn't change. */
  readonly idle?: boolean;
}

export interface SourceLinkOptions {
  userId: string;
  /** This browser's Connect device. */
  deviceId: () => string | null;
  /** What plays here: the engine's `Clock` (the player's store and `readPosition()`). Only read. */
  clock: Clock;
  /** What displays in this browser may show of the track. */
  track?: () => WireTrack | null;
  /** This device's name, for displays in this browser. */
  name?: () => string;
  /** Calls back when the player changes (track, play, pause, seek, speed); `changed()` does the same. */
  watch?: (listener: () => void) => () => void;
  /** The analysis, loaded when frames are first wanted (the page's own hub when the Visualizer is open). */
  hub: () => HubLike | Promise<HubLike>;
  /** Why there can't be live analysis here when the hub doesn't say (`ios`, `no_web_audio` …). */
  why?: () => WhyCode | null;
  /** A report without a socket: `POST /visualizer/sessions/report`. */
  post?: (body: Record<string, unknown>) => Promise<unknown>;
  client?: "web" | "desktop";
  url?: string;
  socket?: SocketFactory;
  /** Null: no BroadcastChannel (tests, old browsers). */
  channel?: ChannelFactory | null;
  ticker?: TickerEnv;
  timers?: Timers;
  random?: () => number;
  /** `Date.now`. */
  wall?: () => number;
  /** `performance.now`: the hub's clock. */
  perf?: () => number;
  online?: (listener: () => void) => () => void;
}

export interface SourceStatus {
  socket: SocketStatus;
  /** Receivers over the socket. */
  receivers: number;
  /** Displays in this browser. */
  companions: number;
  /** Frames a second sent now (the most of both ways). */
  hz: number;
  streams: Stream[];
  ticker: Ticker["kind"];
}

export interface SourceLink {
  /** Somebody follows this device: connect (again). */
  wake(): void;
  /** The page goes away or the person signs out: closes and says bye to displays in this browser. */
  stop(): void;
  /** What the picture here draws. `document` only for something that isn't saved. */
  setPreset(ref: string | null, controls?: Controls, document?: unknown): void;
  setPalette(colors: string[], source: string): void;
  /** How the picture runs here; sent when it changes noticeably, at most every few seconds. */
  setPerformance(performance: PerformanceInfo): void;
  setMode(mode: Mode): void;
  /** The player changed: say so now. */
  changed(): void;
  report(report: Report): void;
  status(): SourceStatus;
  onStatus(listener: (status: SourceStatus) => void): () => void;
}

/** Without receivers for this long the socket closes. */
const IDLE_CLOSE_MS = 60_000;
/** A state while playing at least this often, even when nothing changed. */
const STATE_EVERY_MS = 10_000;
/** Off by more than this (seconds) from where it should be: a seek, say so. */
const JUMP_S = 0.35;
/** A display in this browser without a sign of life for this long is gone. */
const COMPANION_TTL_MS = 12_000;
const MAX_COMPANIONS = 5;
/** Bytes waiting in the browser's socket: more, and frames are skipped (the newest goes when there's room). */
const MAX_BUFFERED = 64 * 1024;
const TICK_MS = 1000;
/** Performance at most this often, unless the backend, the profile or the lowering changed. */
const PERFORMANCE_EVERY_MS = 5000;
/** Frames a second that change by less than this aren't news. */
const PERFORMANCE_FPS_STEP = 5;

interface Companion {
  name: string;
  streams: Set<Stream>;
  hz: number;
  seen: number;
}

const safe = <T>(fn: () => T, fallback: T): T => {
  try {
    return fn();
  } catch {
    return fallback;
  }
};

export function createSourceLink(options: SourceLinkOptions): SourceLink {
  const wall = options.wall ?? Date.now;
  const perf = options.perf ?? (() => performance.now());
  const timers = options.timers ?? browserTimers;
  const tabId = newId();
  const channel = new TabChannel(options.userId, tabId, options.channel === undefined ? undefined : options.channel);
  const companions = new Map<string, Companion>();
  const listeners = new Set<(status: SourceStatus) => void>();

  let stopped = false;
  let remote = { hz: 0, streams: [] as Stream[], receivers: 0 };
  let mode: Mode = "off";
  let preset: { ref: string | null; controls: Controls; document: unknown } | null = null;
  let palette: { colors: string[]; source: string } | null = null;
  let runs: PerformanceInfo | null = null;
  let runsAt = -Infinity;
  let hub: HubLike | null = null;
  let hubLoading = false;
  let subscription: ReturnType<HubLike["subscribe"]> | null = null;
  let sent: WireState | null = null;
  let sentAt = 0;
  let lastSocketFrame = -Infinity;
  let lastChannelFrame = -Infinity;
  let pausedFrames = 0;
  let idleSince: number | null = null;
  let heartbeat: unknown = null;
  let wasPlaying = safe(() => options.clock.playing(), false);
  let lastStatus = "";

  const deviceId = () => idOf(safe(options.deviceId, null));

  const socket = new LiveSocket({
    url: options.url ?? (typeof location !== "undefined" ? socketUrl(location) : "ws://localhost/ws/visualizer"),
    signedIn: true,
    socket: options.socket,
    timers,
    random: options.random,
    wall,
    online: options.online,
    hello: () => {
      const device = deviceId();
      return device ? { type: "hello", version: VERSION, role: "source", device_id: device, client: options.client ?? "web" } : null;
    },
    onOpen: () => {
      sent = null;
      sendState(true);
      if (preset) socket.send({ type: "preset", ...preset });
      if (palette) socket.send({ type: "palette", ...palette });
      if (runs) socket.send({ type: "performance", ...runs });
      sendCompanions();
    },
    onMessage: (message) => received(message),
    onStatus: () => publish(),
  });

  const ticker = createTicker(() => tick(), options.ticker);

  // -------------------------------------------------------------------------------------------------------------------
  // What plays

  const why = (): WhyCode | null => {
    if (!hub) return null;
    const status = safe(() => hub!.status(), null);
    if (!status) return "failed";
    if (typeof status.code === "string" && WHY_CODES.includes(status.code as WhyCode)) return status.code as WhyCode;
    if (status.code === null && status.source === "live") return null;
    if (status.source === "live") return status.silent ? "silent" : null;
    return safe(() => options.why?.() ?? "other", "other");
  };

  const stateAt = (at: number): WireState => {
    const clock = options.clock;
    const status = hub ? safe(() => hub!.status(), null) : null;
    const basis: Basis = status?.basis ?? "none";
    return {
      track_id: idOf(safe(() => clock.trackId(), null)),
      position: Math.max(0, Math.round((safe(() => clock.position(), null) ?? 0) * 1000) / 1000),
      duration: Math.max(0, Math.round(safe(() => clock.duration(), 0) * 1000) / 1000),
      playing: safe(() => clock.playing(), false),
      rate: safe(() => clock.rate(), 1) || 1,
      at: Math.round(at),
      basis,
      reason: basis === "measured" ? null : why(),
      mode,
    };
  };

  /** Track, play state, speed, basis or mode changed, or the position isn't where it should be. */
  const differs = (a: WireState, b: WireState, now: number): boolean => {
    if (a.track_id !== b.track_id || a.playing !== b.playing || a.rate !== b.rate || a.basis !== b.basis || a.reason !== b.reason || a.mode !== b.mode) return true;
    const expected = a.position + (a.playing ? (a.rate * (now - a.at)) / 1000 : 0);
    return Math.abs(expected - b.position) > JUMP_S;
  };

  function sendState(force = false): void {
    const now = socket.clock.now();
    const state = stateAt(now);
    if (!force && sent && !differs(sent, state, now) && !(state.playing && wall() - sentAt >= STATE_EVERY_MS)) return;
    const local = { ...state, at: wall() };
    if (socket.open && socket.send({ type: "state", state })) {
      sent = state;
      sentAt = wall();
    } else if (!socket.open) {
      sent = state;
      sentAt = wall();
    }
    if (companions.size) channel.post(null, deviceId(), { type: "state", state: local, track: safe(() => options.track?.() ?? null, null) });
  }

  /** Displays in this browser that follow whatever plays hear when it starts or stops here. */
  function herald(): void {
    const playing = safe(() => options.clock.playing(), false);
    if (playing === wasPlaying) return;
    wasPlaying = playing;
    here(null);
  }

  function here(to: string | null): void {
    const session = deviceId();
    if (!session) return;
    channel.post(to, session, { type: "here", session, name: safe(() => options.name?.() ?? "", ""), playing: safe(() => options.clock.playing(), false) });
  }

  // -------------------------------------------------------------------------------------------------------------------
  // Who wants what

  const companionStreams = (): Set<Stream> => {
    const out = new Set<Stream>();
    for (const c of companions.values()) for (const s of c.streams) out.add(s);
    return out;
  };

  const companionHz = () => Math.min(MAX_HZ, Math.max(0, ...[...companions.values()].map((c) => c.hz)));

  function retune(): void {
    const streams = new Set<Stream>(remote.hz > 0 ? remote.streams : []);
    for (const s of companionStreams()) streams.add(s);
    const hz = Math.min(MAX_HZ, Math.max(remote.hz > 0 ? remote.hz : 0, companions.size ? companionHz() : 0));
    const wanted = frameStreams([...streams].filter((s) => ANALYSIS_STREAMS.includes(s)));
    if (hz > 0 && wantsFrames(wanted)) {
      const needs: AnalysisNeeds = { levels: wanted.levels || wanted.bands, spectrum: wanted.bands, tempo: wanted.beats, waveform: wanted.waveform, rate: hz };
      if (hub) {
        if (subscription) subscription.setNeeds(needs);
        else subscription = safe(() => hub!.subscribe(needs), null);
      } else loadHub();
      ticker.setRate(hz);
    } else {
      subscription?.stop();
      subscription = null;
      ticker.setRate(0);
    }
    publish();
  }

  function loadHub(): void {
    if (hub || hubLoading || stopped) return;
    hubLoading = true;
    Promise.resolve()
      .then(() => options.hub())
      .then((loaded) => {
        hubLoading = false;
        if (stopped) return;
        hub = loaded;
        retune();
        sendState(true);
      })
      .catch(() => {
        hubLoading = false;
        // Without analysis receivers still get the state (basis "none") and use the stored analysis.
      });
  }

  // -------------------------------------------------------------------------------------------------------------------
  // Frames

  function tick(): void {
    if (stopped || !hub || !subscription) return;
    const playing = safe(() => options.clock.playing(), false);
    if (playing) pausedFrames = 0;
    // Paused: a few more while the picture fades out, then nothing until it plays again.
    else if (pausedFrames > 0 && hub.idle !== false && (hub.idle === true || pausedFrames > 30)) return;
    const status = safe(() => hub!.status(), null);
    if (!status?.source) return;
    const now = perf();
    const frame = hub.frame(now);
    if (!playing) pausedFrames += 1;
    if (remote.hz > 0 && socket.open && socket.buffered < MAX_BUFFERED && now - lastSocketFrame >= 1000 / remote.hz - 2) {
      lastSocketFrame = now;
      socket.send(socketFrame(frame, frameStreams(remote.streams), socket.clock.ready ? socket.clock.now() : null));
    }
    const localHz = companions.size ? companionHz() : 0;
    if (localHz > 0 && now - lastChannelFrame >= 1000 / localHz - 2) {
      const streams = frameStreams(companionStreams());
      if (wantsFrames(streams)) {
        lastChannelFrame = now;
        channel.post(null, deviceId(), channelFrame(frame, streams, wall()));
      }
    }
  }

  // -------------------------------------------------------------------------------------------------------------------
  // The server

  function received(message: Message): void {
    switch (message.type) {
      case "wanted": {
        const hz = typeof message.hz === "number" && Number.isFinite(message.hz) ? Math.max(0, Math.min(MAX_HZ, message.hz)) : 0;
        const receivers = typeof message.receivers === "number" && Number.isFinite(message.receivers) ? Math.max(0, message.receivers) : 0;
        remote = { hz, streams: readStreams(message.streams), receivers };
        idleSince = receivers === 0 ? (idleSince ?? wall()) : null;
        retune();
        break;
      }
      case "relay": {
        const inner = message.message as Message | undefined;
        if (!Array.isArray(message.to) || !inner || typeof inner !== "object" || typeof inner.type !== "string") break;
        for (const id of message.to) {
          if (typeof id !== "string" || !companions.has(id)) continue;
          channel.post(id, deviceId(), inner);
          if (inner.type === "bye") companions.delete(id);
        }
        if (inner.type === "bye") {
          sendCompanions();
          retune();
        }
        break;
      }
      default:
        break; // errors and anything newer: nothing to do
    }
  }

  function sendCompanions(): void {
    const items = [...companions.entries()].slice(0, MAX_COMPANIONS).map(([id, c]) => ({ id, name: c.name }));
    socket.send({ type: "companions", items });
  }

  // -------------------------------------------------------------------------------------------------------------------
  // Displays in this browser

  channel.listen((envelope: Envelope) => {
    if (stopped) return;
    const { m, from } = envelope;
    const session = deviceId();
    if (m.type === "hello" && m.role === "display") {
      const wanted = typeof m.session === "string" ? idOf(m.session) : null;
      if (!session || (wanted !== null && wanted !== session) || !idOf(from)) return;
      const known = companions.has(from);
      if (!known && companions.size >= MAX_COMPANIONS) return;
      const streams = new Set(readStreams(m.streams));
      const hz = typeof m.hz === "number" && Number.isFinite(m.hz) ? Math.max(1, Math.min(MAX_HZ, m.hz)) : 30;
      const name = typeof m.name === "string" ? m.name.slice(0, 80) : "";
      const before = companions.get(from);
      companions.set(from, { name, streams, hz, seen: wall() });
      here(from);
      if (!known) {
        channel.post(from, session, { type: "state", state: { ...stateAt(socket.clock.now()), at: wall() }, track: safe(() => options.track?.() ?? null, null) });
        if (preset) channel.post(from, session, { type: "preset", ...preset });
        if (palette) channel.post(from, session, { type: "palette", ...palette });
      }
      if (!known || before?.name !== name) {
        socket.start(); // so it's in the list of displays and can be cut off there
        sendCompanions();
      }
      if (!known || before?.hz !== hz || [...streams].join() !== [...(before?.streams ?? [])].join()) retune();
      armHeartbeat();
    } else if (m.type === "subscribe" && companions.has(from)) {
      const c = companions.get(from)!;
      c.streams = new Set(readStreams(m.streams));
      if (typeof m.hz === "number" && Number.isFinite(m.hz)) c.hz = Math.max(1, Math.min(MAX_HZ, m.hz));
      retune();
    } else if (m.type === "bye" && companions.delete(from)) {
      sendCompanions();
      retune();
    }
  });

  // -------------------------------------------------------------------------------------------------------------------
  // Once a second: states while playing, forgotten displays, closing when nobody follows

  function beat(): void {
    heartbeat = null;
    if (stopped) return;
    const now = wall();
    let gone = false;
    for (const [id, c] of companions) {
      if (now - c.seen > COMPANION_TTL_MS) {
        companions.delete(id);
        gone = true;
      }
    }
    if (gone) {
      sendCompanions();
      retune();
    }
    if (socket.open || companions.size) sendState();
    if (idleSince !== null && !companions.size && now - idleSince >= IDLE_CLOSE_MS) {
      idleSince = null;
      remote = { hz: 0, streams: [], receivers: 0 };
      retune();
      socket.stop();
    }
    armHeartbeat();
  }

  function armHeartbeat(): void {
    const phase = socket.status().phase;
    const needed = companions.size > 0 || phase === "open" || phase === "connecting";
    if (heartbeat === null && needed && !stopped) heartbeat = timers.setTimeout(beat, TICK_MS);
  }

  const unwatch = options.watch
    ? options.watch(() => {
        try {
          if (socket.open || companions.size) sendState();
          herald();
        } catch {
          // never back into the player
        }
      })
    : () => undefined;

  function publish(): void {
    armHeartbeat();
    const status = link.status();
    const key = JSON.stringify(status);
    if (key === lastStatus) return;
    lastStatus = key;
    for (const listener of [...listeners]) safe(() => listener(status), undefined);
  }

  here(null);

  const link: SourceLink = {
    wake() {
      if (stopped) return;
      try {
        socket.start();
        // Somebody is on the way: another 60 s before an empty connection closes.
        if (remote.receivers === 0) idleSince = wall();
        armHeartbeat();
      } catch {
        // never back into the player
      }
    },
    stop() {
      if (stopped) return;
      stopped = true;
      safe(() => {
        channel.post(null, deviceId(), { type: "bye", reason: "closed" });
        channel.close();
      }, undefined);
      companions.clear();
      unwatch();
      ticker.stop();
      subscription?.stop();
      subscription = null;
      if (heartbeat !== null) timers.clearTimeout(heartbeat);
      heartbeat = null;
      socket.dispose();
      listeners.clear();
    },
    setPreset(ref, controls = {}, document = null) {
      if (stopped) return;
      const next = { ref, controls: { ...controls }, document: ref === null ? document : null };
      const key = JSON.stringify(next);
      if (preset && JSON.stringify(preset) === key) return;
      preset = next;
      safe(() => socket.send({ type: "preset", ...next }), false);
      if (companions.size) channel.post(null, deviceId(), { type: "preset", ...next });
    },
    setPalette(colors, source) {
      if (stopped) return;
      const next = { colors: colors.filter((c) => /^#[0-9a-fA-F]{6}$/.test(c)).slice(0, 6), source };
      if (!next.colors.length || (palette && palette.source === next.source && palette.colors.join() === next.colors.join())) return;
      palette = next;
      safe(() => socket.send({ type: "palette", ...next }), false);
      if (companions.size) channel.post(null, deviceId(), { type: "palette", ...next });
    },
    setPerformance(next) {
      if (stopped) return;
      const now = perf();
      const before = runs;
      const kind = before && before.backend === next.backend && before.profile === next.profile && before.reduced === next.reduced;
      const small = kind && Math.abs((next.fps ?? 0) - (before.fps ?? 0)) < PERFORMANCE_FPS_STEP && Math.abs((next.scale ?? 0) - (before.scale ?? 0)) < 0.05;
      if (small || (kind && now - runsAt < PERFORMANCE_EVERY_MS)) return;
      runs = { ...next };
      runsAt = now;
      safe(() => socket.send({ type: "performance", ...next }), false);
    },
    setMode(next) {
      if (stopped || next === mode) return;
      mode = next;
      safe(() => (socket.open || companions.size ? sendState(true) : undefined), undefined);
    },
    changed() {
      safe(() => {
        if (socket.open || companions.size) sendState();
        herald();
      }, undefined);
    },
    report(report) {
      if (stopped || socket.send({ type: "report", ...report })) return;
      const device = deviceId();
      if (!device || !options.post) return;
      try {
        void Promise.resolve(options.post({ ...report, device_id: device, client: options.client ?? "web" })).catch(() => undefined);
      } catch {
        // a report is never worth an error in the player
      }
    },
    status: () => ({
      socket: socket.status(),
      receivers: remote.receivers,
      companions: companions.size,
      hz: Math.max(remote.hz, companions.size ? companionHz() : 0),
      streams: [...new Set<Stream>([...(remote.hz > 0 ? remote.streams : []), ...companionStreams()])].sort(),
      ticker: ticker.kind,
    }),
    onStatus(listener) {
      listeners.add(listener);
      safe(() => listener(link.status()), undefined);
      return () => {
        listeners.delete(listener);
      };
    },
  };
  return link;
}
