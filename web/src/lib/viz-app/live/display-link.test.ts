import { describe, expect, it } from "vitest";
import { createFrame } from "@/lib/visualizer/analysis/frame";
import { CHANNEL_WAIT_MS, createDisplayLink, createOverlayLink, type DisplayLinkOptions } from "./display-link";
import type { FrameSink, LiveFrame } from "./frames";
import { CLOSE, type Command } from "./protocol";
import { createSourceLink, type HubLike } from "./source-link";
import { FakeBrowser, FakeServer, FakeTime, FakeWorker } from "./testing";

const USER = "11111111-1111-4111-8111-111111111111";
const DEVICE = "0b9c0000-0000-4000-8000-000000000001";
const PHONE = "0b9c0000-0000-4000-8000-000000000002";
const TRACK = "5f0a0000-0000-4000-8000-000000000001";
const ID = "6f1d0000-0000-4000-8000-000000000001";

class Sink implements FrameSink {
  readonly frames: { message: LiveFrame; arrived?: number }[] = [];
  ends = 0;
  push(message: LiveFrame, arrived?: number) {
    this.frames.push({ message, arrived });
  }
  end() {
    this.ends += 1;
  }
}

function world() {
  const time = new FakeTime();
  const server = new FakeServer();
  const browser = new FakeBrowser();
  return { time, server, browser };
}

type World = ReturnType<typeof world>;

function display(w: World, extra: Partial<DisplayLinkOptions> = {}) {
  const link = createDisplayLink({
    userId: USER,
    id: ID,
    name: "Living room TV",
    streams: ["state", "preset", "palette", "levels", "bands", "beats"],
    hz: 30,
    socket: w.server.factory,
    channel: w.browser.factory,
    timers: w.time,
    wall: w.time.wall,
    perf: w.time.perf,
    random: () => 0,
    online: () => () => undefined,
    url: "ws://x/ws/visualizer",
    ...extra,
  });
  const sink = new Sink();
  link.attach(sink);
  const commands: Command[] = [];
  link.onCommand((c) => commands.push(c));
  return { link, sink, commands };
}

/** A player tab in the same browser, with the real source link. */
function player(w: World, playing = true) {
  const worker = new FakeWorker();
  const frame = createFrame(512);
  const hub: HubLike = {
    subscribe: () => ({ setNeeds: () => undefined, stop: () => undefined }),
    frame: () => {
      frame.seq += 1;
      frame.playing = true;
      frame.basis = "measured";
      frame.bass = 0.8;
      return frame;
    },
    status: () => ({ source: "live", basis: "measured", silent: false }),
  };
  const state = { playing };
  const start = w.time.now;
  const link = createSourceLink({
    userId: USER,
    deviceId: () => DEVICE,
    // It plays on: 42 s when the test starts.
    clock: { position: () => 42 + (w.time.now - start) / 1000, duration: () => 200, playing: () => state.playing, rate: () => 1, trackId: () => TRACK },
    track: () => ({ id: TRACK, title: "Night Drive" }),
    name: () => "Chrome on Windows",
    hub: async () => hub,
    socket: w.server.factory,
    channel: w.browser.factory,
    ticker: { worker: () => worker },
    timers: w.time,
    wall: w.time.wall,
    perf: w.time.perf,
    online: () => () => undefined,
    url: "ws://x/ws/visualizer",
  });
  return { link, worker, state };
}

const flush = async () => {
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
};

const frame = (n: number, at: number) => ({ type: "frame", n, p: n / 30, at, playing: true, basis: "measured", lv: btoa("\u0080".repeat(12)) });

describe("a display", () => {
  it("asks this browser first: with the player here, everything comes over the channel and no socket opens", async () => {
    const w = world();
    const p = player(w);
    const d = display(w);
    d.link.start();
    expect(d.link.snapshot()).toMatchObject({ link: "channel", session: { session: DEVICE, name: "Chrome on Windows", live: true } });
    expect(d.link.snapshot().state).toMatchObject({ track_id: TRACK, position: 42, playing: true });
    expect(d.link.snapshot().track).toMatchObject({ title: "Night Drive" });
    // The player connects to be listed, but the display itself never does.
    expect(w.server.sockets.every((s) => s.url === "ws://x/ws/visualizer")).toBe(true);
    const ws = w.server.open();
    expect(ws.sent[0]).toMatchObject({ role: "source" });
    expect(ws.last("companions")).toEqual({ type: "companions", items: [{ id: ID, name: "Living room TV" }] });
    w.time.advance(CHANNEL_WAIT_MS * 2);
    expect(w.server.sockets).toHaveLength(1);
    await flush();
    p.worker.tick();
    expect(d.sink.frames).toHaveLength(1);
    expect(d.sink.frames[0].message.lv).toBeInstanceOf(Uint8Array);
    expect(d.sink.frames[0].arrived).toBe(w.time.perf());
    // Its position moves on by itself, on this browser's clock.
    w.time.advance(2000);
    expect(d.link.clock.position()).toBeCloseTo(42 + (CHANNEL_WAIT_MS * 2 + 2000) / 1000, 2);
    expect(d.link.playback()).toMatchObject({ playing: true, trackId: TRACK });
  });

  it("without a player here, connects after 700 ms and follows what the server says", () => {
    const w = world();
    const d = display(w, { maxBytesPerS: 16_384 });
    const changes: string[] = [];
    d.link.onChange((s) => changes.push(s.link));
    d.link.start();
    expect(w.server.sockets).toHaveLength(0);
    w.time.advance(CHANNEL_WAIT_MS);
    const ws = w.server.current!;
    ws.accept();
    expect(ws.sent[0]).toEqual({
      type: "hello",
      version: 1,
      role: "display",
      id: ID,
      name: "Living room TV",
      session: null,
      streams: ["state", "preset", "palette", "levels", "bands", "beats"],
      hz: 30,
      max_bytes_per_s: 16_384,
    });
    ws.say({ type: "hello", version: 1, role: "display", id: ID, server_time: w.time.now, streams: ["levels", "state"], denied: ["waveform"], hz: 20, max_bytes_per_s: 16_384, ping_s: 20 });
    ws.say({ type: "sessions", items: [{ session: PHONE, name: "Phone", device_type: "phone", online: true, active: true, live: true }] });
    ws.say({ type: "session", session: PHONE, name: "Phone", device_type: "phone", live: true });
    ws.say({ type: "state", state: { track_id: TRACK, position: 10, duration: 100, playing: true, rate: 1, at: w.time.now, basis: "measured", reason: null, mode: "view" }, track: { id: TRACK, title: "x" } });
    ws.say({ type: "preset", ref: "builtin:aurora", controls: { amount: 0.4, "<b>": 1 }, document: null });
    ws.say({ type: "palette", colors: ["#1f7a6d"], source: "artwork" });
    expect(d.link.snapshot()).toMatchObject({
      link: "socket",
      streams: ["state", "levels"],
      denied: ["waveform"],
      hz: 20,
      session: { session: PHONE, live: true },
      sessions: [{ session: PHONE, name: "Phone" }],
      preset: { ref: "builtin:aurora", controls: { amount: 0.4 } },
      palette: { colors: ["#1f7a6d"] },
    });
    expect(changes).toContain("socket");
    // Frames: older or out of order ones don't get through.
    ws.say(frame(5, w.time.now));
    ws.say(frame(4, w.time.now));
    ws.say(frame(6, w.time.now - 1500));
    ws.say(frame(7, w.time.now));
    expect(d.sink.frames.map((f) => f.message.n)).toEqual([5, 7]);
    ws.say(frame(3000, w.time.now));
    ws.say(frame(2, w.time.now)); // the player's page started again
    expect(d.sink.frames.map((f) => f.message.n)).toEqual([5, 7, 3000, 2]);
    // Another player: what was shown ends, the new one's state comes.
    const ends = d.sink.ends;
    ws.say({ type: "session", session: null, name: null, device_type: null, live: false });
    expect(d.sink.ends).toBe(ends + 1);
    expect(d.link.snapshot().state).toBeNull();
  });

  it("asks for fewer frames while they come late, and for more once the way is quick again", () => {
    const w = world();
    const d = display(w, { channel: null });
    d.link.start();
    const ws = w.server.open({ streams: ["levels"], hz: 30 });
    const ping = ws.last("ping")!;
    ws.say({ type: "pong", t: ping.t, server: ping.t });
    let n = 0;
    let late = 0;
    // A way that gets slow keeps frames in its buffers: each comes later than the one before, never older.
    const send = (lateMs: number, seconds: number) => {
      for (let i = 0; i < seconds * 10; i += 1) {
        w.time.advance(100);
        late = lateMs > late ? Math.min(lateMs, late + 50) : lateMs;
        ws.say(frame((n += 1), w.time.now - late));
      }
    };
    send(50, 2);
    expect(ws.of("subscribe")).toHaveLength(0);
    send(4000, 7);
    expect(ws.last("subscribe")).toMatchObject({ hz: 15, streams: ["state", "preset", "palette", "levels", "bands", "beats"] });
    expect(d.link.snapshot().slowed).toBe(true);
    send(4000, 7);
    expect(ws.last("subscribe")).toMatchObject({ hz: 8 });
    send(30, 31);
    expect(ws.last("subscribe")).toMatchObject({ hz: 15 });
    send(30, 31);
    expect(ws.last("subscribe")).toMatchObject({ hz: 30 });
    expect(d.link.snapshot().slowed).toBe(false);
  });

  it("does what the Displays page says, and remembers the player and name for the next connection", () => {
    const w = world();
    const d = display(w, { channel: null });
    d.link.start();
    const ws = w.server.open();
    ws.say({ type: "command", action: "follow", session: PHONE });
    ws.say({ type: "command", action: "name", name: "Kitchen" });
    ws.say({ type: "command", action: "brightness", value: 0.01 });
    ws.say({ type: "command", action: "preset", ref: null });
    ws.say({ type: "command", action: "rm -rf" });
    expect(d.commands).toEqual([
      { action: "follow", session: PHONE },
      { action: "name", name: "Kitchen" },
      { action: "brightness", value: 0.05 },
      { action: "preset", ref: null },
    ]);
    ws.drop(1006);
    w.time.advance(1000);
    w.server.current!.accept();
    expect(w.server.current!.sent[0]).toMatchObject({ session: PHONE, name: "Kitchen" });
    d.link.showing({ preset_ref: "builtin:aurora", basis: "measured" });
    expect(w.server.current!.of("status")).toHaveLength(0); // not open yet: sent once it is
    w.server.current!.say({ type: "hello", server_time: w.time.now });
    d.link.follow(null);
    expect(w.server.current!.last("follow")).toEqual({ type: "follow", session: null });
    d.link.showing({ preset_ref: "builtin:aurora", basis: "measured" });
    d.link.showing({ preset_ref: "builtin:aurora", basis: "measured" });
    d.link.showing({ preset_ref: "builtin:aurora", basis: "measured" });
    expect(w.server.current!.of("status")).toHaveLength(1);
  });

  it("hands over to the socket when the player here stops (whatever plays), and back when it plays", async () => {
    const w = world();
    const p = player(w);
    const d = display(w);
    d.link.start();
    expect(d.link.snapshot().link).toBe("channel");
    p.state.playing = false;
    p.link.changed();
    expect(d.link.snapshot().link).toBe("connecting");
    expect(d.sink.ends).toBeGreaterThan(0);
    const mine = w.server.current!;
    mine.accept();
    expect(mine.sent[0]).toMatchObject({ role: "display", id: ID });
    // The player forgot the display (it said bye): it's no companion now.
    expect(p.link.status().companions).toBe(0);
    p.state.playing = true;
    p.link.changed();
    expect(d.link.snapshot().link).toBe("channel");
    expect(mine.closedWith).toBe(1000);
    expect(p.link.status().companions).toBe(1);
  });

  it("stays away when the player here cuts it off, and when its tab is gone it uses the socket", () => {
    const w = world();
    const p = player(w);
    const d = display(w);
    d.link.start();
    const ws = w.server.open();
    ws.say({ type: "relay", to: [ID], message: { type: "bye", reason: "cut_off" } });
    expect(d.link.snapshot()).toMatchObject({ link: "stopped", code: CLOSE.CUT_OFF, reason: "cut_off" });
    w.time.advance(60_000);
    expect(w.server.sockets).toHaveLength(1);

    const v = world();
    const q = player(v);
    const e = display(v);
    e.link.start();
    q.link.stop(); // closed: bye "closed"
    expect(e.link.snapshot().link).toBe("connecting");
    void p;
  });

  it("a player tab that vanishes without a word is given up after 12 s", () => {
    const w = world();
    const d = display(w);
    d.link.start();
    // A tab that answered once and then crashed.
    w.browser.post(`sonara-visualizer:${USER}`, { v: 1, from: "tab", to: ID, session: DEVICE, m: { type: "here", session: DEVICE, name: "x", playing: true } });
    expect(d.link.snapshot().link).toBe("channel");
    w.time.advance(15_000);
    expect(d.link.snapshot().link).toBe("connecting");
  });
});

describe("an overlay", () => {
  it("says hello with its token, has no channel, reloads when told, and stays away when its address stops working", () => {
    const w = world();
    const commands: Command[] = [];
    const o = createOverlayLink({ token: "viz_abc", id: ID, socket: w.server.factory, timers: w.time, wall: w.time.wall, perf: w.time.perf, online: () => () => undefined, url: "ws://x/ws/visualizer" });
    o.onCommand((c) => commands.push(c));
    o.start();
    expect(w.browser.channels).toBe(0);
    const ws = w.server.current!;
    ws.accept();
    expect(ws.sent[0]).toEqual({ type: "hello", version: 1, role: "overlay", id: ID, token: "viz_abc" });
    expect(JSON.stringify(ws.url)).not.toContain("viz_abc");
    ws.say({ type: "hello", server_time: w.time.now, streams: ["state", "levels"], hz: 30 });
    ws.say({ type: "state", state: null, track: null });
    expect(o.snapshot().state).toBeNull();
    ws.say({ type: "overlay", action: "reload" });
    expect(commands).toEqual([{ action: "reload" }]);
    o.subscribe(["state"], 5);
    expect(ws.last("subscribe")).toEqual({ type: "subscribe", streams: ["state"], hz: 5 });
    ws.say({ type: "bye", reason: "revoked" });
    ws.drop(CLOSE.UNAUTHENTICATED);
    w.time.advance(120_000);
    expect(w.server.sockets).toHaveLength(1);
    expect(o.snapshot()).toMatchObject({ link: "stopped", code: CLOSE.UNAUTHENTICATED, reason: "revoked" });
    o.stop();
    expect(w.time.pending).toBe(0);
  });
});
