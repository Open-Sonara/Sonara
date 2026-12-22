import { describe, expect, it, vi } from "vitest";
import { createFrame } from "@/lib/visualizer/analysis/frame";
import type { AnalysisNeeds } from "@/lib/visualizer/analysis/sources/types";
import { channelName } from "./protocol";
import { createSourceLink, type HubLike } from "./source-link";
import { FakeBrowser, FakeServer, FakeTime, FakeWorker } from "./testing";

const USER = "11111111-1111-4111-8111-111111111111";
const DEVICE = "0b9c0000-0000-4000-8000-000000000001";
const OTHER = "0b9c0000-0000-4000-8000-000000000002";
const TRACK = "5f0a0000-0000-4000-8000-000000000001";
const DISPLAY = "6f1d0000-0000-4000-8000-000000000001";

class FakeHub implements HubLike {
  needs: AnalysisNeeds | null = null;
  frames = 0;
  source: string | null = "live";
  idle = false;
  broken = false;
  private readonly current = createFrame(512);

  subscribe(needs: AnalysisNeeds) {
    this.needs = needs;
    return { setNeeds: (next: AnalysisNeeds) => (this.needs = next), stop: () => (this.needs = null) };
  }

  frame() {
    if (this.broken) throw new Error("the hub broke");
    this.frames += 1;
    this.current.seq += 1;
    this.current.playing = true;
    this.current.basis = this.source === "live" ? "measured" : "none";
    this.current.bass = 0.5;
    this.current.beats = 3;
    this.current.bands.fill(0.25);
    return this.current;
  }

  status() {
    return { source: this.source, basis: this.source === "live" ? ("measured" as const) : ("none" as const), silent: false };
  }
}

function setup(options: { hub?: () => Promise<HubLike> } = {}) {
  const time = new FakeTime();
  const server = new FakeServer();
  const browser = new FakeBrowser();
  const worker = new FakeWorker();
  const hub = new FakeHub();
  const player = {
    position: 12,
    since: time.now,
    duration: 200,
    playing: true,
    rate: 1,
    track: TRACK as string | null,
    broken: false,
    /** Where it is now: it moves on while playing, as a real one does. */
    at: () => player.position + (player.playing ? (time.now - player.since) / 1000 : 0),
    seek(position: number) {
      player.position = position;
      player.since = time.now;
    },
    pause() {
      player.position = player.at();
      player.playing = false;
    },
    play() {
      player.since = time.now;
      player.playing = true;
    },
  };
  const check = () => {
    if (player.broken) throw new Error("the player's store broke");
  };
  let watcher: (() => void) | null = null;
  let loads = 0;
  const posted: Record<string, unknown>[] = [];
  const link = createSourceLink({
    userId: USER,
    deviceId: () => DEVICE,
    clock: {
      position: () => (check(), player.at()),
      duration: () => player.duration,
      playing: () => (check(), player.playing),
      rate: () => player.rate,
      trackId: () => (check(), player.track),
    },
    track: () => ({ id: TRACK, title: "Night Drive", artists: ["Ana"] }),
    name: () => "Chrome on Windows",
    watch: (listener) => {
      watcher = listener;
      return () => (watcher = null);
    },
    hub:
      options.hub ??
      (async () => {
        loads += 1;
        return hub;
      }),
    post: async (body) => posted.push(body),
    socket: server.factory,
    channel: browser.factory,
    ticker: { worker: () => worker, setInterval: time.setInterval, clearInterval: time.clearInterval },
    timers: time,
    wall: time.wall,
    perf: time.perf,
    random: () => 0,
    online: () => () => undefined,
    url: "ws://x/ws/visualizer",
  });
  const display = (m: Record<string, unknown>, from = DISPLAY) => browser.post(channelName(USER), { v: 1, from, to: null, session: null, m });
  const hello = (extra: Record<string, unknown> = {}, from = DISPLAY) =>
    display({ type: "hello", version: 1, role: "display", id: from, name: "Kitchen", session: null, streams: ["state", "levels", "bands"], hz: 15, ...extra }, from);
  return { time, server, browser, worker, hub, player, link, posted, display, hello, loads: () => loads, changed: () => watcher?.() };
}

const flush = async () => {
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
};

describe("the player's live link", () => {
  it("connects only when somebody follows, and then says what plays", () => {
    const t = setup();
    t.link.setPreset("builtin:aurora", { amount: 0.4 });
    t.link.setPalette(["#1f7a6d", "#59c9a5", "red"], "artwork");
    expect(t.server.sockets).toHaveLength(0);
    t.link.wake();
    const ws = t.server.open({ role: "source", session: DEVICE, max_hz: 30 });
    expect(ws.sent[0]).toEqual({ type: "hello", version: 1, role: "source", device_id: DEVICE, client: "web" });
    expect(ws.last("state")!.state).toMatchObject({ track_id: TRACK, position: 12, duration: 200, playing: true, rate: 1, basis: "none", reason: null, mode: "off" });
    expect(ws.last("preset")).toEqual({ type: "preset", ref: "builtin:aurora", controls: { amount: 0.4 }, document: null });
    expect(ws.last("palette")).toEqual({ type: "palette", colors: ["#1f7a6d", "#59c9a5"], source: "artwork" });
    expect(ws.last("companions")).toEqual({ type: "companions", items: [] });
    // Nobody wants frames: the analysis isn't even loaded.
    ws.say({ type: "wanted", hz: 0, streams: [], receivers: 1 });
    expect(t.loads()).toBe(0);
    expect(t.link.status()).toMatchObject({ receivers: 1, hz: 0, ticker: "none" });
  });

  it("sends only the streams and the rate wanted, on the server's clock once it's known", async () => {
    const t = setup();
    t.link.wake();
    const ws = t.server.open();
    ws.say({ type: "wanted", hz: 10, streams: ["levels", "beats", "state"], receivers: 2 });
    await flush();
    expect(t.loads()).toBe(1);
    expect(t.hub.needs).toEqual({ levels: true, spectrum: false, tempo: true, waveform: false, rate: 10 });
    expect(t.worker.received.at(-1)).toBe(100);
    t.worker.tick();
    const first = ws.last("frame")!;
    expect(first).toMatchObject({ type: "frame", playing: true, basis: "measured" });
    expect(first.lv).toEqual(expect.any(String));
    expect(first.bt).toHaveLength(5);
    expect(first.bd).toBeUndefined();
    expect(first.at).toBeUndefined(); // the server stamps it until a round trip was measured
    // Ticks quicker than wanted send nothing.
    t.time.advance(50);
    t.worker.tick();
    expect(ws.of("frame")).toHaveLength(1);
    const ping = ws.last("ping")!;
    ws.say({ type: "pong", t: ping.t, server: (ping.t as number) + 5000 + (t.time.now - (ping.t as number)) / 2 });
    t.time.advance(60);
    t.worker.tick();
    expect(ws.last("frame")!.at).toBe(t.time.now + 5000);
    // A state says now what the picture rests on.
    expect(ws.last("state")!.state).toMatchObject({ basis: "measured", reason: null });
  });

  it("paused: a few frames while the picture fades, then none until it plays again", async () => {
    const t = setup();
    t.link.wake();
    const ws = t.server.open();
    ws.say({ type: "wanted", hz: 30, streams: ["levels"], receivers: 1 });
    await flush();
    t.player.playing = false;
    for (let i = 0; i < 3; i += 1) {
      t.time.advance(40);
      t.worker.tick();
    }
    const fading = ws.of("frame").length;
    expect(fading).toBe(3);
    t.hub.idle = true;
    t.time.advance(40);
    t.worker.tick();
    expect(ws.of("frame")).toHaveLength(fading);
    t.player.playing = true;
    t.time.advance(40);
    t.worker.tick();
    expect(ws.of("frame")).toHaveLength(fading + 1);
  });

  it("skips frames while the browser's socket is full, and sends none without analysis", async () => {
    const t = setup();
    t.link.wake();
    const ws = t.server.open();
    ws.say({ type: "wanted", hz: 30, streams: ["levels"], receivers: 1 });
    await flush();
    ws.bufferedAmount = 100_000;
    t.worker.tick();
    expect(ws.of("frame")).toHaveLength(0);
    ws.bufferedAmount = 0;
    t.hub.source = null;
    t.worker.tick();
    expect(ws.of("frame")).toHaveLength(0);
  });

  it("says when something changed and every 10 s while playing, not at every update of the store", () => {
    const t = setup();
    t.link.wake();
    const ws = t.server.open();
    const states = () => ws.of("state").length;
    const before = states();
    for (let i = 0; i < 10; i += 1) {
      t.time.advance(100);
      t.changed();
    }
    expect(states()).toBe(before);
    t.player.seek(90);
    t.changed();
    expect(states()).toBe(before + 1);
    t.player.pause();
    t.changed();
    expect(ws.last("state")!.state).toMatchObject({ playing: false, position: 90 });
    t.link.setMode("immersive");
    expect(ws.last("state")!.state).toMatchObject({ mode: "immersive" });
    const paused = states();
    t.time.advance(30_000);
    expect(states()).toBe(paused); // paused: nothing moves, nothing to say
    t.player.play();
    t.changed();
    const playing = states();
    t.time.advance(10_500);
    expect(states()).toBe(playing + 1);
  });

  it("lets go 60 s after the last receiver, and comes back when asked again", () => {
    const t = setup();
    t.link.wake();
    const ws = t.server.open();
    ws.say({ type: "wanted", hz: 20, streams: ["levels"], receivers: 1 });
    ws.say({ type: "wanted", hz: 0, streams: [], receivers: 0 });
    t.time.advance(59_000);
    expect(ws.closedWith).toBeNull();
    t.time.advance(2000);
    expect(ws.closedWith).toBe(1000);
    expect(t.link.status().socket.phase).toBe("stopped");
    t.link.wake();
    expect(t.server.sockets).toHaveLength(2);
  });

  it("answers displays in this browser, lists them, and gives them frames as bytes", async () => {
    const t = setup();
    t.link.setPreset("builtin:aurora");
    expect(t.browser.messages("here")[0]).toMatchObject({ to: null, session: DEVICE, m: { session: DEVICE, playing: true } });
    t.hello();
    const toDisplay = t.browser.messages().filter((e) => e.to === DISPLAY);
    expect(toDisplay.map((e) => e.m.type)).toEqual(["here", "state", "preset"]);
    expect(toDisplay[1].m).toMatchObject({ state: { track_id: TRACK, at: t.time.now }, track: { title: "Night Drive" } });
    // It's connected so the display is in the list of displays and can be cut off there.
    const ws = t.server.open();
    expect(ws.last("companions")).toEqual({ type: "companions", items: [{ id: DISPLAY, name: "Kitchen" }] });
    await flush();
    expect(t.hub.needs).toMatchObject({ spectrum: true, levels: true, rate: 15 });
    t.worker.tick();
    const frame = t.browser.messages("frame").at(-1)!;
    expect(frame.session).toBe(DEVICE);
    expect(frame.m.lv).toBeInstanceOf(Uint8Array);
    expect(frame.m.bd).toBeInstanceOf(Uint8Array);
    expect(frame.m.at).toBe(t.time.now);
    expect(ws.of("frame")).toHaveLength(0); // nobody over there asked
    // Somebody following another device isn't one of these; a display that goes is forgotten.
    t.hello({ session: OTHER }, "6f1d0000-0000-4000-8000-000000000002");
    expect(t.link.status().companions).toBe(1);
    t.display({ type: "bye" });
    expect(ws.last("companions")).toEqual({ type: "companions", items: [] });
    expect(t.hub.needs).toBeNull();
    t.hello();
    expect(t.link.status().companions).toBe(1);
    t.time.advance(13_000);
    expect(t.link.status().companions).toBe(0);
  });

  it("passes on what the server has for displays in this browser: bye, commands", () => {
    const t = setup();
    t.hello();
    const ws = t.server.open();
    ws.say({ type: "relay", to: [DISPLAY, OTHER], message: { type: "command", action: "preset", ref: "builtin:pulse" } });
    ws.say({ type: "relay", to: [DISPLAY], message: { type: "bye", reason: "cut_off" } });
    const relayed = t.browser.messages().filter((e) => e.to === DISPLAY && (e.m.type === "command" || e.m.type === "bye"));
    expect(relayed.map((e) => e.m)).toEqual([
      { type: "command", action: "preset", ref: "builtin:pulse" },
      { type: "bye", reason: "cut_off" },
    ]);
    expect(t.browser.messages().filter((e) => e.to === OTHER)).toHaveLength(0);
    expect(ws.last("companions")).toEqual({ type: "companions", items: [] });
  });

  it("never fails into the player: a broken store, hub or loader is caught", async () => {
    const t = setup({ hub: () => Promise.reject(new Error("no engine")) });
    t.player.broken = true;
    expect(() => t.link.wake()).not.toThrow();
    const ws = t.server.open();
    expect(() => t.changed()).not.toThrow();
    expect(() => t.link.setMode("view")).not.toThrow();
    expect(() => t.link.changed()).not.toThrow();
    ws.say({ type: "wanted", hz: 30, streams: ["levels"], receivers: 1 });
    await flush();
    t.player.broken = false;
    t.time.advance(1000);
    expect(ws.last("state")!.state).toMatchObject({ basis: "none", track_id: TRACK });

    const u = setup();
    u.link.wake();
    const ws2 = u.server.open();
    ws2.say({ type: "wanted", hz: 30, streams: ["levels"], receivers: 1 });
    await flush();
    u.hub.broken = true;
    expect(() => u.worker.tick()).not.toThrow();
    expect(ws2.of("frame")).toHaveLength(0);
  });

  it("reports over the socket, or without one by POST, in codes only", () => {
    const t = setup();
    t.link.report({ event: "started", preset_ref: "builtin:aurora", mode: "view", backend: "webgl2", cause: "person" });
    expect(t.posted).toEqual([{ event: "started", preset_ref: "builtin:aurora", mode: "view", backend: "webgl2", cause: "person", device_id: DEVICE, client: "web" }]);
    t.link.wake();
    const ws = t.server.open();
    t.link.report({ event: "error", code: "shader_compile" });
    expect(ws.last("report")).toEqual({ type: "report", event: "error", code: "shader_compile" });
    expect(t.posted).toHaveLength(1);
  });

  it("says how the picture runs when that changes noticeably, and again after a reconnect", () => {
    const t = setup();
    const runs = { fps: 60, frame_ms: 4.2, backend: "webgl2" as const, profile: "high", scale: 1, reduced: false };
    t.link.setPerformance(runs);
    t.link.wake();
    const ws = t.server.open();
    expect(ws.last("performance")).toEqual({ type: "performance", ...runs });
    const count = () => ws.sent.filter((m) => m.type === "performance").length;
    const before = count();
    // A few frames more or less aren't news, also later.
    t.link.setPerformance({ ...runs, fps: 57 });
    t.time.advance(10_000);
    t.link.setPerformance({ ...runs, fps: 58 });
    expect(count()).toBe(before);
    // Lowered quality is, at once.
    t.link.setPerformance({ ...runs, fps: 40, reduced: true, profile: "balanced" });
    expect(ws.last("performance")).toMatchObject({ fps: 40, reduced: true, profile: "balanced" });
    // A bigger change in frames a second: at most every 5 s.
    t.link.setPerformance({ ...runs, fps: 30, reduced: true, profile: "balanced" });
    expect(count()).toBe(before + 1);
    t.time.advance(5_000);
    t.link.setPerformance({ ...runs, fps: 30, reduced: true, profile: "balanced" });
    expect(ws.last("performance")).toMatchObject({ fps: 30 });
  });

  it("stops: bye to displays here, socket closed, nothing more", () => {
    const t = setup();
    t.hello();
    const ws = t.server.open();
    t.link.stop();
    expect(t.browser.messages("bye").at(-1)).toMatchObject({ to: null, m: { reason: "closed" } });
    expect(ws.closedWith).toBe(1000);
    const sent = t.browser.posted.length;
    t.hello();
    t.link.wake();
    expect(t.browser.posted.length).toBe(sent);
    expect(t.server.sockets).toHaveLength(1);
    expect(t.time.pending).toBe(0);
  });
});

describe("unsaved presets", () => {
  it("travel with their document; saved ones by reference", () => {
    const t = setup();
    t.link.wake();
    const ws = t.server.open();
    t.link.setPreset(null, {}, { version: 1, name: "Draft" });
    expect(ws.last("preset")).toEqual({ type: "preset", ref: null, controls: {}, document: { version: 1, name: "Draft" } });
    t.link.setPreset("preset:7b2e0000-0000-4000-8000-000000000001", { amount: 1 }, { ignored: true });
    expect(ws.last("preset")!.document).toBeNull();
    const count = ws.of("preset").length;
    t.link.setPreset("preset:7b2e0000-0000-4000-8000-000000000001", { amount: 1 });
    expect(ws.of("preset")).toHaveLength(count);
    vi.restoreAllMocks();
  });
});
