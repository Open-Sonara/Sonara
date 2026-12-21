import { afterEach, describe, expect, it, vi } from "vitest";
import { describeDevice } from "./device-info";
import { HeartbeatElection } from "./leader";
import {
  RateGuard,
  ReportScheduler,
  connectSocketUrl,
  interpolatePosition,
  parseServerEvent,
  reconnectDelay,
  stateValidAt,
} from "./protocol";

describe("describeDevice", () => {
  it("names common browsers and platforms", () => {
    const chromeWin = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
    expect(describeDevice(chromeWin)).toEqual({ name: "Chrome on Windows", device_type: "browser" });
    const edge = `${chromeWin} Edg/131.0.0.0`;
    expect(describeDevice(edge).name).toBe("Edge on Windows");
    const firefoxLinux = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0";
    expect(describeDevice(firefoxLinux).name).toBe("Firefox on Linux");
    const safariMac = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15";
    expect(describeDevice(safariMac)).toEqual({ name: "Safari on Mac", device_type: "browser" });
  });

  it("tells phones and tablets apart", () => {
    const iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1";
    expect(describeDevice(iphone)).toEqual({ name: "Safari on iPhone", device_type: "mobile" });
    const androidPhone = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36";
    expect(describeDevice(androidPhone)).toEqual({ name: "Chrome on Android", device_type: "mobile" });
    const androidTablet = "Mozilla/5.0 (Linux; Android 14; SM-X710) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
    expect(describeDevice(androidTablet).device_type).toBe("tablet");
    // iPadOS reports a Mac; touch points give it away.
    const ipad = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15";
    expect(describeDevice(ipad, 5)).toEqual({ name: "Safari on iPad", device_type: "tablet" });
  });
});

describe("Connect protocol helpers", () => {
  it("builds the socket URL on the page's own origin", () => {
    expect(connectSocketUrl({ protocol: "https:", host: "music.example.org" }, "abc")).toBe("wss://music.example.org/ws/connect?device_id=abc");
    expect(connectSocketUrl({ protocol: "http:", host: "localhost:8080" }, "abc")).toBe("ws://localhost:8080/ws/connect?device_id=abc");
  });

  it("parses known events only", () => {
    expect(parseServerEvent('{"type":"active","device_id":"d"}')).toEqual({ type: "active", device_id: "d" });
    expect(parseServerEvent('{"type":"visualizer","id":"a","by":"flow","action":"stop"}')).toMatchObject({ type: "visualizer", action: "stop" });
    expect(parseServerEvent('{"type":"nope"}')).toBeNull();
    expect(parseServerEvent("not json")).toBeNull();
    expect(parseServerEvent(42)).toBeNull();
  });

  it("backs off exponentially up to 30 s", () => {
    const mid = () => 0.5;
    expect(reconnectDelay(0, mid)).toBe(1000);
    expect(reconnectDelay(3, mid)).toBe(8000);
    expect(reconnectDelay(10, mid)).toBe(30000);
    expect(reconnectDelay(0, () => 0)).toBe(800);
  });

  it("moves a playing device's position on and stops at the end", () => {
    const state = { track_id: "t", position_ms: 10_000, duration_ms: 12_000, playing: true };
    expect(interpolatePosition(state, 1_000, 2_500)).toBe(11_500);
    expect(interpolatePosition(state, 1_000, 9_000)).toBe(12_000);
    expect(interpolatePosition({ ...state, playing: false }, 1_000, 9_000)).toBe(10_000);
    expect(interpolatePosition(null, 0, 0)).toBe(0);
  });

  it("trusts at most 15 s of a snapshot's age", () => {
    const now = Date.parse("2026-01-01T00:01:00Z");
    expect(stateValidAt({ track_id: null, updated_at: "2026-01-01T00:00:55Z" }, now, false)).toBe(now - 5_000);
    expect(stateValidAt({ track_id: null, updated_at: "2025-12-31T00:00:00Z" }, now, false)).toBe(now - 15_000);
    expect(stateValidAt({ track_id: null, updated_at: "2026-01-01T00:05:00Z" }, now, false)).toBe(now);
    expect(stateValidAt({ track_id: null, updated_at: "2026-01-01T00:00:00Z" }, now, true)).toBe(now);
  });

  it("limits outgoing messages per window", () => {
    const guard = new RateGuard(3, 10_000);
    expect([guard.take(0), guard.take(1), guard.take(2), guard.take(3)]).toEqual([true, true, true, false]);
    expect(guard.take(10_001)).toBe(true);
  });
});

describe("ReportScheduler", () => {
  afterEach(() => vi.useRealTimers());

  it("reports changes at once, collapses bursts and keeps a heartbeat", () => {
    vi.useFakeTimers();
    vi.setSystemTime(0);
    const send = vi.fn();
    const scheduler = new ReportScheduler(send);
    scheduler.changed();
    expect(send).toHaveBeenCalledTimes(1);
    // A burst within the gap becomes one trailing report.
    for (let i = 0; i < 20; i++) scheduler.changed();
    expect(send).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(1_000);
    expect(send).toHaveBeenCalledTimes(2);
    // Heartbeats only after ~10 s of silence.
    vi.advanceTimersByTime(5_000);
    scheduler.heartbeat();
    expect(send).toHaveBeenCalledTimes(2);
    vi.advanceTimersByTime(5_000);
    scheduler.heartbeat();
    expect(send).toHaveBeenCalledTimes(3);
    scheduler.stop();
  });
});

class FakeHub {
  channels: FakeChannel[] = [];
  create(): FakeChannel {
    const channel = new FakeChannel(this);
    this.channels.push(channel);
    return channel;
  }
}

class FakeChannel {
  private listeners = new Set<(event: MessageEvent) => void>();
  closed = false;
  constructor(private hub: FakeHub) {}
  postMessage(message: unknown) {
    if (this.closed) return;
    for (const other of this.hub.channels) {
      if (other !== this && !other.closed) {
        const data = structuredClone(message);
        queueMicrotask(() => other.listeners.forEach((l) => l({ data } as MessageEvent)));
      }
    }
  }
  addEventListener(_: "message", listener: (event: MessageEvent) => void) {
    this.listeners.add(listener);
  }
  removeEventListener(_: "message", listener: (event: MessageEvent) => void) {
    this.listeners.delete(listener);
  }
  close() {
    this.closed = true;
  }
}

describe("HeartbeatElection (BroadcastChannel fallback)", () => {
  afterEach(() => vi.useRealTimers());

  it("elects one leader and hands over when it leaves", async () => {
    vi.useFakeTimers();
    const hub = new FakeHub();
    const leaders: Record<string, boolean> = {};
    const make = (id: string) => {
      const election = new HeartbeatElection(hub.create(), id, (leader) => (leaders[id] = leader));
      election.start();
      return election;
    };
    const a = make("a");
    await vi.advanceTimersByTimeAsync(700);
    expect(leaders.a).toBe(true);
    const b = make("b");
    await vi.advanceTimersByTimeAsync(5_000);
    expect(leaders.b ?? false).toBe(false);
    expect(a.isLeader).toBe(true);

    a.stop();
    await vi.advanceTimersByTimeAsync(500);
    expect(leaders.a).toBe(false);
    expect(b.isLeader).toBe(true);
    b.stop();
  });

  it("ends up with one leader when tabs start together, and a lower id wins a conflict", async () => {
    vi.useFakeTimers();
    const hub = new FakeHub();
    const elections = ["m", "x"].map((id) => {
      const e = new HeartbeatElection(hub.create(), id, () => {});
      e.start();
      return e;
    });
    await vi.advanceTimersByTimeAsync(4_000);
    expect(elections.filter((e) => e.isLeader)).toHaveLength(1);
    const leader = elections.find((e) => e.isLeader)!;
    // Another tab claims with a higher id: the leader keeps the role.
    const raw = hub.create();
    raw.postMessage({ kind: "leader", id: "zz" });
    await vi.advanceTimersByTimeAsync(10);
    expect(leader.isLeader).toBe(true);
    // A lower id wins.
    raw.postMessage({ kind: "leader", id: "a" });
    await vi.advanceTimersByTimeAsync(10);
    expect(leader.isLeader).toBe(false);
    elections.forEach((e) => e.stop());
  });
});
