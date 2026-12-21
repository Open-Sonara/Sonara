import { describe, expect, it } from "vitest";
import { ServerClock, followClock, PING_BURST, PING_EVERY_MS, PING_GAP_MS } from "./clock";
import { readFrame } from "./frames";
import { CLOSE, envelopeOf, messageOf, positionAt, readCommand, readPalette, readSessions, readState, readTrack } from "./protocol";
import { LiveSocket, retryDelay } from "./socket";
import { FakeServer, FakeTime, FakeWorker } from "./testing";
import { createTicker } from "./timer";

const TRACK = "5f0a0000-0000-4000-8000-000000000001";
const ODD: unknown[] = [null, true, 0, -1, 1e308, "", "x", "\u0000", [], {}, { type: 5 }, NaN, Infinity, "9".repeat(300_000)];

describe("messages from outside", () => {
  it("are read only as described, whatever comes", () => {
    for (const value of ODD) {
      expect(() => messageOf(value)).not.toThrow();
      expect(() => readState(value)).not.toThrow();
      expect(() => readTrack(value)).not.toThrow();
      expect(() => readSessions(value)).not.toThrow();
      expect(() => envelopeOf(value)).not.toThrow();
      expect(() => readFrame(value)).not.toThrow();
    }
    expect(messageOf("not json")).toBeNull();
    expect(messageOf("[1]")).toBeNull();
    expect(messageOf(JSON.stringify({ type: "x".repeat(41) }))).toBeNull();
    expect(messageOf(JSON.stringify({ type: "state", a: 1 }))).toEqual({ type: "state", a: 1 });
  });

  it("a state keeps its words and nothing else", () => {
    const state = readState({ track_id: TRACK.toUpperCase(), position: -3, duration: 200, playing: true, rate: 99, at: 5, basis: "measured", reason: "silent", mode: "view", title: "x" });
    expect(state).toEqual({ track_id: TRACK, position: 0, duration: 200, playing: true, rate: 1, at: 5, basis: "measured", reason: null, mode: "view" });
    expect(readState({ basis: "estimated", reason: "device", mode: "nope" })).toMatchObject({ basis: "estimated", reason: "device", mode: "off", track_id: null });
    expect(readState({ basis: "<b>", reason: "<b>" })).toMatchObject({ basis: "none", reason: null });
  });

  it("tracks, palettes, commands and lists", () => {
    expect(readTrack({ id: "no", title: 5, artists: ["A", 3], album: null, artwork: true, key: "k".repeat(65) })).toEqual({ artists: ["A"], album: null, artwork: true });
    expect(readPalette({ type: "palette", colors: ["#aabbcc", "red", "#000"], source: "artwork" })).toEqual({ colors: ["#aabbcc"], source: "artwork" });
    expect(readPalette({ type: "palette", colors: ["red"] })).toBeNull();
    expect(readCommand({ type: "command", action: "brightness", value: 7 })).toEqual({ action: "brightness", value: 1 });
    expect(readCommand({ type: "command", action: "follow", session: "nope" })).toEqual({ action: "follow", session: null });
    expect(readCommand({ type: "command", action: "eval" })).toBeNull();
    expect(readSessions([{ session: TRACK, name: "Phone", online: true }, { session: "x" }])).toEqual([{ session: TRACK, name: "Phone", device_type: "", online: true, active: false, live: false }]);
  });

  it("envelopes of the channel need their version and sender", () => {
    expect(envelopeOf({ v: 1, from: "a", to: null, session: null, m: { type: "here" } })).toMatchObject({ from: "a", m: { type: "here" } });
    expect(envelopeOf({ v: 2, from: "a", m: { type: "here" } })).toBeNull();
    expect(envelopeOf({ v: 1, m: { type: "here" } })).toBeNull();
  });

  it("a frame keeps its time", () => {
    const frame = readFrame({ type: "frame", n: 3, p: 1.5, playing: true, basis: "measured", at: 1234, lv: btoa("x".repeat(12)) });
    expect(frame).toMatchObject({ n: 3, at: 1234, playing: true });
    expect(frame?.lv?.length).toBe(12);
    expect(readFrame({ type: "frame", n: 3, p: 1, lv: "!!" })?.lv).toBeUndefined();
  });

  it("the position moves on by itself, never past the end", () => {
    const state = { position: 10, duration: 12, playing: true, rate: 2, at: 1000 };
    expect(positionAt(state, 1500)).toBe(11);
    expect(positionAt(state, 9000)).toBe(12);
    expect(positionAt({ ...state, playing: false }, 9000)).toBe(10);
    expect(positionAt(state, 0)).toBe(10); // a clock behind doesn't move it back
  });
});

describe("the server's clock", () => {
  it("takes the quickest of the last round trips", () => {
    let now = 10_000;
    const clock = new ServerClock(() => now);
    expect(clock.ready).toBe(false);
    clock.hint(15_000, 10_000);
    expect(clock.offset).toBe(5000);
    clock.sample(9_000, 14_100, 10_000); // 1 s on the way: off by up to 500 ms
    clock.sample(9_980, 14_990, 10_000); // 20 ms: the better one
    expect(clock.ready).toBe(true);
    expect(clock.offset).toBe(5000);
    expect(clock.roundTrip).toBe(20);
    now = 20_000;
    expect(clock.now()).toBe(25_000);
    clock.sample(20_000, 1, 19_000); // answered before it was asked: not a round trip
    clock.sample("x", 1);
    expect(clock.offset).toBe(5000);
    for (let i = 0; i < 8; i += 1) clock.sample(30_000, 35_200, 30_100);
    expect(clock.offset).toBe(5150); // the old quick ones are forgotten
  });

  it("follows a player elsewhere between two states", () => {
    let now = 0;
    const clock = followClock(() => now);
    expect(clock.position()).toBeNull();
    clock.set({ track_id: TRACK, position: 30, duration: 200, playing: true, rate: 1.5, at: 0, basis: "measured", reason: null, mode: "view" });
    now = 2000;
    expect(clock.position()).toBe(33);
    expect(clock.trackId()).toBe(TRACK);
    expect(clock.rate()).toBe(1.5);
    clock.set(null);
    expect(clock.playing()).toBe(false);
  });
});

describe("the socket", () => {
  const make = (signedIn = true) => {
    const time = new FakeTime();
    const server = new FakeServer();
    let online: (() => void) | null = null;
    const socket = new LiveSocket({
      url: "ws://x/ws/visualizer",
      signedIn,
      hello: () => ({ type: "hello", version: 1, role: "display" }),
      onMessage: () => undefined,
      socket: server.factory,
      timers: time,
      wall: time.wall,
      random: () => 0,
      online: (listener) => {
        online = listener;
        return () => undefined;
      },
    });
    return { time, server, socket, online: () => online?.() };
  };

  it("says hello first, then measures the clock: five quick pings, then every 20 s", () => {
    const { time, server, socket } = make();
    socket.start();
    const ws = server.current!;
    ws.accept();
    expect(ws.sent).toEqual([{ type: "hello", version: 1, role: "display" }]);
    expect(socket.open).toBe(false);
    ws.say({ type: "hello", server_time: time.now + 3000 });
    expect(socket.open).toBe(true);
    time.advance(PING_GAP_MS * PING_BURST);
    expect(ws.of("ping")).toHaveLength(PING_BURST);
    time.advance(PING_EVERY_MS);
    expect(ws.of("ping")).toHaveLength(PING_BURST + 1);
    const t = ws.last("ping")!.t as number;
    time.advance(40);
    const way = time.now - t;
    ws.say({ type: "pong", t, server: t + 3000 + way / 2 });
    expect(socket.clock.ready).toBe(true);
    expect(socket.clock.offset).toBe(3000);
  });

  it("comes back after 1, 2, 4 … 30 s, and at once when the browser is online again", () => {
    const { time, server, socket, online } = make();
    socket.start();
    server.open().drop(1006);
    expect(socket.status()).toMatchObject({ phase: "waiting", code: 1006, retryAt: time.now + 1000 });
    time.advance(1000);
    expect(server.sockets).toHaveLength(2);
    server.current!.drop(1006);
    expect(socket.status().retryAt).toBe(time.now + 2000);
    online();
    expect(server.sockets).toHaveLength(3);
    for (let i = 0; i < 8; i += 1) {
      server.current!.drop(1006);
      time.advance(30_000);
    }
    expect(retryDelay(1006, 20, () => 1)).toBe(39_000);
  });

  it("stays away when the close says so, and after 4401 tries once more when signed in", () => {
    for (const code of [CLOSE.BAD_HELLO, CLOSE.FORBIDDEN, CLOSE.UNKNOWN_DEVICE, CLOSE.REPLACED, CLOSE.CUT_OFF]) {
      const { time, server, socket } = make();
      socket.start();
      server.open().drop(code);
      time.advance(120_000);
      expect(server.sockets).toHaveLength(1);
      expect(socket.status()).toMatchObject({ phase: "stopped", code });
      socket.start(); // somebody did something
      expect(server.sockets).toHaveLength(2);
    }
    const signedIn = make(true);
    signedIn.socket.start();
    signedIn.server.open().drop(CLOSE.UNAUTHENTICATED);
    signedIn.time.advance(1000);
    expect(signedIn.server.sockets).toHaveLength(2);
    signedIn.server.current!.drop(CLOSE.UNAUTHENTICATED);
    signedIn.time.advance(60_000);
    expect(signedIn.server.sockets).toHaveLength(2);
    expect(signedIn.socket.status().phase).toBe("stopped");
    const overlay = make(false);
    overlay.socket.start();
    overlay.server.open().drop(CLOSE.UNAUTHENTICATED);
    expect(overlay.socket.status().phase).toBe("stopped");
  });

  it("switched off waits a minute, full half a minute, and being online doesn't hurry them", () => {
    expect(retryDelay(CLOSE.OFF, 0)).toBe(60_000);
    expect(retryDelay(CLOSE.TOO_MANY, 0)).toBe(30_000);
    const { time, server, socket, online } = make();
    socket.start();
    server.open().drop(CLOSE.OFF);
    online();
    time.advance(59_000);
    expect(server.sockets).toHaveLength(1);
    time.advance(1000);
    expect(server.sockets).toHaveLength(2);
  });

  it("keeps the server's bye and sends nothing while closed", () => {
    const { server, socket } = make();
    expect(socket.send({ type: "x" })).toBe(false);
    socket.start();
    const ws = server.open();
    ws.say({ type: "bye", reason: "revoked" });
    ws.drop(CLOSE.UNAUTHENTICATED);
    expect(socket.status().reason).toBe("revoked");
    expect(socket.send({ type: "x" })).toBe(false);
  });
});

describe("the tick", () => {
  it("comes from a worker, so a hidden tab keeps its pace, and from the page's timer without one", () => {
    const time = new FakeTime();
    const worker = new FakeWorker();
    let ticks = 0;
    const ticker = createTicker(() => (ticks += 1), { worker: () => worker, setInterval: time.setInterval, clearInterval: time.clearInterval });
    expect(ticker.kind).toBe("none");
    ticker.setRate(20);
    expect(worker.received).toEqual([50]);
    expect(ticker.kind).toBe("worker");
    worker.tick();
    worker.tick();
    expect(ticks).toBe(2);
    worker.onerror?.({});
    expect(worker.terminated).toBe(true);
    expect(ticker.kind).toBe("timer");
    time.advance(1000);
    expect(ticks).toBe(22);
    ticker.setRate(0);
    time.advance(1000);
    expect(ticks).toBe(22);
    ticker.stop();

    let plain = 0;
    const fallback = createTicker(
      () => {
        plain += 1;
        throw new Error("a frame that fails");
      },
      { worker: null, setInterval: time.setInterval, clearInterval: time.clearInterval },
    );
    fallback.setRate(10);
    time.advance(1000);
    expect(plain).toBe(10);
    expect(fallback.kind).toBe("timer");
    fallback.stop();
    time.advance(1000);
    expect(plain).toBe(10);
  });
});
