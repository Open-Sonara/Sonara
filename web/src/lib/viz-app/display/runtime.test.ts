import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { loadBuiltin } from "@/lib/visualizer/presets/index";
import type { StageEnv } from "@/lib/visualizer/render/stage";
import { CAPABLE, fakeCanvases, MemoryStore, type FakeCanvases } from "@/lib/visualizer/render/testing";
import { Ticker } from "@/lib/visualizer/render/ticker";
import { Watchdog } from "@/lib/visualizer/render/watchdog";
import { vizCapabilities, vizSettings } from "../fixtures";
import { CLOSE } from "../live/protocol";
import { FakeBrowser, FakeServer, FakeTime } from "../live/testing";
import { defaultDisplay } from "./options";
import { startDisplay, type DisplayHooks, type DisplayInputs, type DisplayView } from "./runtime";

const net = vi.hoisted(() => ({
  calls: [] as { path: string; query?: unknown }[],
  presets: new Map<string, { name: string; document: unknown }>(),
}));

vi.mock("@/lib/api/client", () => ({
  api: {
    get: vi.fn(async (path: string, init?: { query?: unknown }) => {
      net.calls.push({ path, query: init?.query });
      if (path.endsWith("/palette")) return { items: [] };
      if (path.endsWith("/analysis")) return { state: "preparing", retry_after_ms: 5000 };
      throw new Error(`nothing at ${path}`);
    }),
  },
}));
vi.mock("@/lib/api/endpoints", () => ({ tracksApi: { lyrics: vi.fn(async () => null) } }));
vi.mock("@/lib/viz-app/api", async (load) => {
  const real = await load<typeof import("@/lib/viz-app/api")>();
  return {
    ...real,
    vizApi: {
      ...real.vizApi,
      preset: vi.fn(async (ref: string) => {
        const found = net.presets.get(ref);
        if (!found) throw new Error("gone");
        return found;
      }),
    },
  };
});

const USER = "11111111-1111-4111-8111-111111111111";
const ID = "6f1d0000-0000-4000-8000-000000000001";
const PHONE = "0b9c0000-0000-4000-8000-000000000002";
const TRACK = "5f0a0000-0000-4000-8000-000000000001";
const STROBE = "preset:7a000000-0000-4000-8000-000000000001";

let canvases: FakeCanvases;
beforeAll(() => {
  canvases = fakeCanvases();
});
afterAll(() => canvases.restore());
const running: { stop(): void }[] = [];
beforeEach(() => {
  net.calls.length = 0;
  net.presets.clear();
});
afterEach(() => {
  for (const run of running.splice(0)) run.stop();
});

const settle = async () => {
  for (let i = 0; i < 20; i += 1) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
  for (let i = 0; i < 20; i += 1) await Promise.resolve();
};

function world() {
  const time = new FakeTime();
  const server = new FakeServer();
  const browser = new FakeBrowser();
  const asked = new Map<number, (now: number) => void>();
  let handles = 0;
  const ask = (callback: (now: number) => void) => {
    asked.set((handles += 1), callback);
    return handles;
  };
  const ticker = new Ticker({
    request: ask,
    cancel: (handle) => void asked.delete(handle),
    later: (callback) => ask(() => callback()),
    clear: (handle) => void asked.delete(handle),
    now: time.perf,
    hidden: () => false,
    onVisibility: () => () => undefined,
  });
  const env: Partial<StageEnv> = {
    ticker,
    watchdog: new Watchdog(new MemoryStore()),
    capabilities: () => CAPABLE,
    canvas: () => document.createElement("canvas"),
    pixelRatio: () => 1,
    observeSize: (_element, listener) => {
      listener(640, 360);
      return () => undefined;
    },
    observeView: (_element, listener) => {
      listener(true);
      return () => undefined;
    },
    now: time.perf,
  };
  /** One frame of the screen: the stage draws if it asked to. */
  const paint = () => {
    const callbacks = [...asked.values()];
    asked.clear();
    for (const callback of callbacks) callback(time.perf());
  };
  return { time, server, browser, env, paint, asked };
}

type World = ReturnType<typeof world>;

function inputs(over: Partial<DisplayInputs> = {}): DisplayInputs {
  return {
    userId: USER,
    options: { ...defaultDisplay(ID), name: "Living room TV" },
    settings: vizSettings(),
    capabilities: vizCapabilities({ stored_analysis: true, default_preset: "builtin:aurora" }),
    lyricsPrefs: { word_highlight: true, estimate_words: false },
    ...over,
  };
}

function display(w: World, over: Partial<DisplayInputs> = {}, hooks: Partial<DisplayHooks> = {}) {
  const views: DisplayView[] = [];
  const container = document.createElement("div");
  const run = startDisplay(container, inputs(over), {
    onView: (view) => views.push(view),
    env: w.env,
    link: { socket: w.server.factory, channel: w.browser.factory, timers: w.time, wall: w.time.wall, perf: w.time.perf, url: "ws://x/ws/visualizer", online: () => () => undefined },
    fetchImage: async () => null,
    fonts: async () => ({ display: "serif", body: "sans-serif" }),
    now: w.time.wall,
    perf: w.time.perf,
    ...hooks,
  });
  running.push(run);
  return { run, views, container, last: () => views.at(-1)! };
}

/** The server takes the display, and a phone plays. */
function connect(w: World) {
  w.time.advance(800);
  const ws = w.server.open({ role: "display", id: ID, streams: ["state", "preset", "palette", "levels", "bands", "beats"], hz: 30 });
  ws.say({ type: "session", session: PHONE, name: "Phone", device_type: "phone", live: true });
  ws.say({ type: "state", state: { track_id: TRACK, position: 10, duration: 3600 * 2, playing: true, rate: 1, at: w.time.now, basis: "measured", reason: null, mode: "view" }, track: { id: TRACK, title: "Night Drive", artists: ["Kai"] } });
  ws.say({ type: "preset", ref: "builtin:aurora", controls: {}, document: null });
  return ws;
}

/** The preset is compiled and the stage draws (its layers load with `import()`). */
async function drawing(w: World, d: ReturnType<typeof display>) {
  await vi.waitFor(
    () => {
      w.paint();
      expect(d.run.stage.status.state).toBe("running");
    },
    { timeout: 5000 },
  );
}

let n = 0;
const frame = (w: World) => ({ type: "frame", n: (n += 1), p: 10 + n / 30, at: w.time.now, playing: true, basis: "measured", lv: btoa("\u0080".repeat(12)) });

describe("a display", () => {
  it("says it's live only while the player's own analysis comes, and tells the server what it shows", async () => {
    const w = world();
    const d = display(w);
    expect(d.last().status.title).toBe("Connecting…");
    const ws = connect(w);
    await vi.waitFor(() => expect(d.last().preset).toMatchObject({ ref: "builtin:aurora", note: null }));
    await drawing(w, d);
    expect(d.last().status).toMatchObject({ tone: "still", title: "Not reacting" });
    // Live frames: the picture is the phone's own.
    for (let i = 0; i < 60; i += 1) {
      w.time.advance(33);
      ws.say(frame(w));
      w.paint();
    }
    await settle();
    expect(d.last().status).toMatchObject({ tone: "live", title: "Live from Phone" });
    expect(ws.last("status")).toMatchObject({ preset_ref: "builtin:aurora", basis: "measured" });
    // No frames for a while: not live any more.
    for (let i = 0; i < 90; i += 1) {
      w.time.advance(33);
      w.paint();
    }
    await settle();
    expect(d.last().status.tone).not.toBe("live");
    d.run.stop();
  });

  it("asks for the stored analysis only when no frames come", async () => {
    const w = world();
    const d = display(w);
    const ws = connect(w);
    await drawing(w, d);
    for (let i = 0; i < 100; i += 1) {
      w.time.advance(33);
      ws.say(frame(w));
      w.paint();
    }
    await settle();
    const asked = () => net.calls.filter((c) => c.path.endsWith("/analysis"));
    // The live frames came within 2.5 s of the song: nothing to ask for.
    expect(asked()).toHaveLength(0);
    d.run.stop();

    const w2 = world();
    const quiet = display(w2);
    connect(w2);
    await settle();
    w2.time.advance(2600);
    await settle();
    expect(asked()).toEqual([{ path: "/visualizer/analysis", query: { track_id: TRACK } }]);
    // It's being made: asked again a few times, then no more.
    for (let i = 0; i < 20; i += 1) {
      w2.time.advance(30_000);
      await settle();
    }
    expect(asked()).toHaveLength(9);
    quiet.run.stop();
  });

  it("never shows a preset that flashes strongly by itself, and says so", async () => {
    const aurora = await loadBuiltin("aurora");
    net.presets.set(STROBE, { name: "Strobe", document: { ...aurora, meta: { ...aurora!.meta, name: "Strobe" }, accessibility: { ...aurora!.accessibility, flashing: "strong" } } });
    const w = world();
    const d = display(w);
    const ws = connect(w);
    ws.say({ type: "preset", ref: STROBE, controls: {}, document: null });
    await vi.waitFor(() => expect(d.last().preset.note).not.toBeNull());
    expect(d.last().preset).toMatchObject({ ref: "builtin:aurora", note: "Strobe flashes strongly, which a display never shows by itself." });
    d.run.stop();
  });

  it("shows its own preset instead of the player's, and the player's again when told", async () => {
    const w = world();
    const commands: string[] = [];
    const d = display(w, { options: { ...defaultDisplay(ID), preset: "builtin:spectrum" } }, { onCommand: (c) => commands.push(c.action) });
    const ws = connect(w);
    await vi.waitFor(() => expect(d.last().preset.ref).toBe("builtin:spectrum"));
    ws.say({ type: "command", action: "preset", ref: null });
    ws.say({ type: "command", action: "brightness", value: 0.5 });
    ws.say({ type: "command", action: "follow", session: PHONE });
    await vi.waitFor(() => expect(d.last().preset.ref).toBe("builtin:aurora"));
    expect(commands).toEqual(["preset", "brightness", "follow"]);
    expect(ws.last("follow")).toBeUndefined(); // it was told by the server: nothing to send back
    d.run.stop();
  });

  it("says why it stopped and connects again when asked", async () => {
    const w = world();
    const d = display(w);
    const ws = connect(w);
    await settle();
    ws.drop(CLOSE.CUT_OFF);
    await settle();
    expect(d.last().status).toMatchObject({ title: "This display was cut off", action: "connect" });
    w.time.advance(60_000);
    expect(w.server.sockets).toHaveLength(1); // stays dark until somebody asks
    d.run.connectAgain();
    w.time.advance(800);
    expect(w.server.sockets).toHaveLength(2);
    d.run.stop();
  });

  it("runs an hour without anything growing, and lets go of everything when it stops", async () => {
    const w = world();
    const d = display(w, { options: { ...defaultDisplay(ID), profile: "low" } });
    const ws = connect(w);
    await drawing(w, d);
    const timersAtStart = w.time.pending;
    const gl = () => canvases.gl.reduce((sum, c) => sum + c.alive.size, 0);
    const draws = () => canvases.gl.reduce((sum, c) => sum + c.draws, 0);
    const drawsAtStart = draws();
    let aliveAfterAMinute = 0;
    let viewsAfterAMinute = 0;
    // An hour at 30 frames a second, a frame of the screen for each, a pong now and then.
    for (let s = 0; s < 3600; s += 1) {
      for (let i = 0; i < 30; i += 1) {
        w.time.advance(1000 / 30);
        ws.say(frame(w));
        w.paint();
      }
      if (s % 20 === 0) {
        const ping = ws.last("ping");
        if (ping) ws.say({ type: "pong", t: ping.t, server: ping.t });
      }
      if (s === 60) {
        await settle();
        aliveAfterAMinute = gl();
        viewsAfterAMinute = d.views.length;
      }
    }
    await settle();
    expect(d.last().status.tone).toBe("live");
    // It drew all along (a frame of the screen each time, at 30 a second for "Low").
    expect(draws() - drawsAtStart).toBeGreaterThanOrEqual(3600 * 30);
    expect(gl()).toBeLessThanOrEqual(aliveAfterAMinute);
    expect(w.time.pending).toBeLessThanOrEqual(timersAtStart + 2);
    expect(w.asked.size).toBeLessThanOrEqual(1);
    expect(d.container.childElementCount).toBe(1);
    // Views are told on change only, not per frame.
    expect(d.views.length - viewsAfterAMinute).toBeLessThan(20);
    // The socket keeps nothing it sent: only the few messages of a connection, a ping every 20 s and the status.
    expect(ws.sent.length).toBeLessThan(400);
    d.run.stop();
    expect(w.asked.size).toBe(0);
    expect(ws.closedWith).not.toBeNull();
    expect(d.container.childElementCount).toBe(0);
  }, 120_000);
});
