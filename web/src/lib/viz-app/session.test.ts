import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Track } from "@/lib/player/types";

// --- stand-ins: a stage that records, a hub, the server and the live wire ---------------------------------------------------

interface FakeStage {
  element: HTMLCanvasElement;
  status: { state: string; backend: string | null; ref: string | null; name: string | null; problems: unknown[]; reason: string | null };
  document: unknown;
  shows: { ref: string; deliberate?: boolean }[];
  attached: (HTMLElement | null)[];
  quality: unknown[];
  safety: { flashing: string; brightness: number; intensity: number; motion: string }[];
  disposed: boolean;
  fail: Set<string>;
  onStatus: (status: FakeStage["status"]) => void;
  /** The controls that do something now (all of the document's when null). */
  only: string[] | null;
  moved: [string, unknown][];
  readonly controls: string[];
}

const made = vi.hoisted(() => ({ stages: [] as unknown[] }));

vi.mock("@/lib/visualizer/render/stage", () => ({
  NO_MEDIA: {},
  createStage: (_container: unknown, options: { onStatus: (s: unknown) => void }) => {
    const stage: FakeStage & Record<string, unknown> = {
      element: document.createElement("canvas"),
      status: { state: "empty", backend: "webgl2", ref: null, name: null, problems: [], reason: null },
      document: null,
      shows: [],
      attached: [],
      quality: [],
      safety: [],
      disposed: false,
      fail: new Set(),
      onStatus: options.onStatus,
      only: null,
      moved: [],
      get controls() {
        return stage.only ?? ((stage.document as { controls?: { id: string }[] } | null)?.controls ?? []).map((c) => c.id);
      },
      setControl: (id: string, value: unknown) => {
        stage.moved.push([id, value]);
        return true;
      },
      async show(doc: unknown, opts: { ref: string; deliberate?: boolean }) {
        if (stage.fail.has(opts.ref)) return { shown: false, superseded: false, error: { code: "bad_shader", message: "The shader didn’t compile." }, notes: [], problems: [] };
        stage.document = doc;
        stage.shows.push({ ref: opts.ref, deliberate: opts.deliberate });
        stage.status = { ...stage.status, state: "running", ref: opts.ref };
        options.onStatus(stage.status);
        return { shown: true, superseded: false, error: null, notes: [], problems: [] };
      },
      update: vi.fn(async () => undefined),
      setQuality: (q: unknown) => stage.quality.push(q),
      setAdaptive: vi.fn(),
      setSafety: (s: FakeStage["safety"][number]) => stage.safety.push(s),
      setBackend: vi.fn(async () => undefined),
      setPalette: vi.fn(),
      setMedia: vi.fn(),
      attach: (el: HTMLElement | null) => stage.attached.push(el),
      pause: vi.fn(),
      resume: vi.fn(),
      dispose: () => (stage.disposed = true),
      stats: () => ({ fps: 60, frameMs: 4, gpuMs: null, scale: 1, width: 400, height: 400, backend: "webgl2", dropped: 0, reduced: false, objects: 0 }),
    };
    made.stages.push(stage);
    return stage;
  },
}));

const hub = vi.hoisted(() => ({
  addSource: vi.fn(),
  onStatus: vi.fn(() => () => undefined),
  setOffset: vi.fn(),
  playing: true,
  status: () => ({ source: "live", basis: true, beatBasis: "estimated", reason: null, silent: false, delayMs: 30, delayClamped: false }),
}));
vi.mock("./hub", () => ({ pageHub: async () => hub }));

const live = vi.hoisted(() => ({ livePreset: vi.fn(), livePalette: vi.fn(), livePerformance: vi.fn(), liveMode: vi.fn(), liveReport: vi.fn(), sharePageHub: vi.fn() }));
vi.mock("./live/player", () => live);

const server = vi.hoisted(() => ({
  pick: vi.fn(),
  palettes: vi.fn(async () => ({ items: [] })),
  analysis: vi.fn(),
  resolved: vi.fn(),
  used: vi.fn(async () => ({})),
  usage: vi.fn(),
  forgetUsage: vi.fn(),
}));
const marks = vi.hoisted(() => vi.fn(async () => ({})));
vi.mock("./api", async (original) => {
  const real = await original<typeof import("./api")>();
  return { ...real, vizApi: { ...real.vizApi, mark: marks } };
});
vi.mock("./player-api", async (original) => ({ ...(await original<typeof import("./player-api")>()), playerApi: server }));
// jsdom can't read colors off a canvas: the theme's colors aren't what is tested here.
vi.mock("./palette", async (original) => ({ ...(await original<typeof import("./palette")>()), themeColors: () => null, coverColors: () => [] }));
vi.mock("./media", async (original) => ({ ...(await original<typeof import("./media")>()), stageFonts: async () => ({ display: "serif", body: "serif" }) }));

import { DEVICE_DEFAULTS } from "./device";
import { closeViz, openViz, useVizPlayer } from "./player";
import { resetVizSession, vizSession } from "./session";
import type { VizSettings } from "./types";

const settings: VizSettings = {
  enabled: true,
  start_preset: null,
  palette: { source: "preset", colors: [], behavior: "fixed", locked: false, look: "normal" },
  keep_choice: "song",
  rules_enabled: true,
  rotation_collection: null,
  track_info: "change",
  lyrics: { on: false, style: "line", size: 1, position: "bottom", background: true },
  disabled_categories: [],
  safety: { flashing: "standard", motion: "standard", brightness: 1, contrast: 1, intensity: 1, speed: 1 },
  privacy: { displays: true, overlays: true, waveform_to_apps: false, usage: false },
  artwork_motion: true,
};

const track = (id: string): Track => ({ id, title: `Song ${id}`, artists: [{ id: "a", name: "Signal Garden" }], album: null, duration_ms: 40_000, artwork_url: null, stream_url: "" });
const picked = (ref: string, by = "rule") => ({ preset: { ref, name: ref, category: "spectrum", flashing: "none", motion: "low", preview_url: null }, collection: null, by, reason: `A rule chose ${ref}.`, rule: null, palette: null, palette_from: null, intensity: null, brightness: null, mode: null, transition: null, skipped: [] });
const stage = () => made.stages.at(-1) as FakeStage;
const settle = () => new Promise((done) => setTimeout(done, 0));
async function until(check: () => boolean) {
  for (let i = 0; i < 200 && !check(); i += 1) await settle();
  expect(check()).toBe(true);
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  made.stages.length = 0;
  for (const fn of Object.values(live)) fn.mockClear();
  server.pick.mockReset();
  server.used.mockClear();
  useVizPlayer.setState({ mode: null, from: null, needsClick: false, consent: null, notice: null });
});
afterEach(() => {
  closeViz({ all: true });
  resetVizSession();
});

function start(trackId = "t1") {
  const session = vizSession();
  session.update({ settings, device: DEVICE_DEFAULTS, track: track(trackId), on: true });
  openViz("view");
  return session;
}

describe("the player's picture", () => {
  it("makes one stage on first use and moves it between places without starting again", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    const view = document.createElement("div");
    const immersive = document.createElement("div");
    const leaveView = session.place(view, "view");
    await until(() => stage()?.shows.length === 1);
    const leaveImmersive = session.place(immersive, "immersive");
    await until(() => stage().attached.at(-1) === immersive);
    leaveImmersive();
    expect(stage().attached.at(-1)).toBe(view);
    leaveView();
    expect(made.stages).toHaveLength(1);
    expect(stage().shows.map((s) => s.ref)).toEqual(["builtin:halo"]);
    expect(live.liveMode).toHaveBeenCalledWith("view");
  });

  it("asks the server once per song, and tells other devices what shows", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    expect(server.pick).toHaveBeenCalledTimes(1);
    expect(server.pick.mock.calls[0][0]).toMatchObject({ track_id: "t1" });
    expect(live.livePreset).toHaveBeenCalledWith("builtin:halo", {});
    expect(live.liveReport).toHaveBeenCalledWith(expect.objectContaining({ event: "started", preset_ref: "builtin:halo", mode: "view", cause: "rule" }));
    expect(useVizPlayer.getState().why).toBe("A rule chose builtin:halo.");
    session.update({ track: track("t1") });
    await settle();
    expect(server.pick).toHaveBeenCalledTimes(1);
    server.pick.mockResolvedValue(picked("builtin:vinyl"));
    session.update({ track: track("t2") });
    await until(() => stage().shows.length === 2);
    expect(stage().shows.at(-1)?.ref).toBe("builtin:vinyl");
    expect(live.liveReport).toHaveBeenCalledWith(expect.objectContaining({ event: "preset", preset_ref: "builtin:vinyl", previous_preset_ref: "builtin:halo" }));
  });

  it("keeps a person's choice for the song, then follows the server again", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    expect(await session.choose("builtin:minimal")).toBe("done");
    expect(stage().shows.at(-1)).toEqual({ ref: "builtin:minimal", deliberate: true });
    session.update({ track: track("t2") });
    await until(() => stage().shows.at(-1)?.ref === "builtin:halo");
  });

  it("keeps it across songs when the person said so", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    session.update({ settings: { ...settings, keep_choice: "always" } });
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    await session.choose("builtin:minimal");
    session.update({ track: track("t2") });
    await settle();
    await settle();
    expect(stage().shows.at(-1)?.ref).toBe("builtin:minimal");
    expect(JSON.parse(localStorage.getItem("sonara.visualizer.held") ?? "{}")).toMatchObject({ ref: "builtin:minimal", scope: "always" });
  });

  it("shows this device's order when the server doesn't answer", async () => {
    server.pick.mockRejectedValue(new Error("offline"));
    const session = start();
    session.update({ device: { ...DEVICE_DEFAULTS, default_preset: "builtin:vinyl" } });
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    expect(stage().shows[0].ref).toBe("builtin:vinyl");
  });

  it("asks before strong flashing, and a failed preset leaves the last one with a sentence", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    stage().fail.add("builtin:spectrum");
    expect(await session.choose("builtin:spectrum")).toBe("failed");
    expect(useVizPlayer.getState().notice).toBe("The shader didn’t compile.");
    expect(live.liveReport).toHaveBeenCalledWith(expect.objectContaining({ event: "error", preset_ref: "builtin:spectrum", code: "bad_shader" }));
    expect(stage().shows.at(-1)?.ref).toBe("builtin:halo");
  });

  it("says when a preset was stopped, and counts a lost graphics context", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    const s = stage();
    s.onStatus({ ...s.status, state: "stopped", backend: "lite", reason: "The preset stopped with an error." });
    expect(useVizPlayer.getState().stage).toMatchObject({ state: "stopped", reason: "The preset stopped with an error." });
    expect(live.liveReport).toHaveBeenCalledWith(expect.objectContaining({ event: "error", code: "stopped" }));
    expect(live.liveReport).toHaveBeenCalledWith(expect.objectContaining({ event: "fallback", backend: "lite" }));
    s.element.dispatchEvent(new Event("webglcontextlost"));
    expect(live.liveReport).toHaveBeenCalledWith(expect.objectContaining({ event: "context_lost" }));
  });

  it("offers the preset's controls that do something in the picture drawn now, moves them and keeps them", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      server.pick.mockResolvedValue(picked("builtin:aurora"));
      const session = start();
      session.place(document.createElement("div"), "view");
      await until(() => stage()?.shows.length === 1);
      const quick = useVizPlayer.getState().quick;
      expect(quick.length).toBeGreaterThan(1);
      const number = quick.find((c) => c.type === "number")!;
      expect(number.value).toBeGreaterThanOrEqual(0);
      expect(number.value).toBeLessThanOrEqual(1);
      expect(session.setControl(number.id, 0.9)).toBe(true);
      expect(session.setControl("not-a-control", 1)).toBe(false);
      expect(stage().moved).toEqual([[number.id, 0.9]]);
      live.livePreset.mockClear();
      await vi.advanceTimersByTimeAsync(1_000);
      expect(marks).toHaveBeenCalledWith("builtin:aurora", { controls: { [number.id]: 0.9 } });
      expect(live.livePreset).toHaveBeenLastCalledWith("builtin:aurora", { [number.id]: 0.9 });
      // A simpler scene without WebGL 2 moves fewer of them; the lightweight picture none.
      const s = stage();
      s.only = [quick[0].id];
      s.onStatus({ ...s.status, backend: "canvas2d" });
      expect(useVizPlayer.getState().quick.map((c) => c.id)).toEqual([quick[0].id]);
      s.only = [];
      s.onStatus({ ...s.status, backend: "lite" });
      expect(useVizPlayer.getState().quick).toEqual([]);
      await session.resetControls();
      await vi.advanceTimersByTimeAsync(1_000);
      expect(marks).toHaveBeenLastCalledWith("builtin:aurora", { controls: null });
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps the person's limits: reduced motion, no unlimited flashing without consent, calmer in ambient", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    session.update({ settings: { ...settings, safety: { ...settings.safety, flashing: "full", intensity: 0.8 } }, reducedMotion: true });
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    expect(stage().safety.at(-1)).toMatchObject({ flashing: "reduced", motion: "reduced", intensity: 0.8 });
    session.update({ reducedMotion: false });
    expect(stage().safety.at(-1)).toMatchObject({ flashing: "standard", motion: "standard" });
    session.update({ device: { ...DEVICE_DEFAULTS, strong_allowed: true, profile: "ultra" } });
    expect(stage().safety.at(-1)).toMatchObject({ flashing: "full" });
    expect(stage().quality.at(-1)).toBe("ultra");
    openViz("ambient");
    await settle();
    expect(stage().quality.at(-1)).toBe("low");
  });

  it("answers workflows: open, a preset, closed", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = vizSession();
    session.update({ settings, device: DEVICE_DEFAULTS, track: track("t1"), on: true });
    expect(await session.obey({ action: "preset", preset: "builtin:vinyl" })).toBe("not_open");
    expect(await session.obey({ action: "start", mode: "view" })).toBe("done");
    expect(useVizPlayer.getState().mode).toBe("view");
    session.place(document.createElement("div"), "view");
    await until(() => (stage()?.shows.length ?? 0) >= 1);
    expect(await session.obey({ action: "preset", preset: "builtin:vinyl" })).toBe("done");
    await until(() => stage().shows.at(-1)?.ref === "builtin:vinyl");
    expect(live.liveReport).toHaveBeenCalledWith(expect.objectContaining({ event: "preset", cause: "flow" }));
    expect(await session.obey({ action: "stop" })).toBe("done");
    expect(useVizPlayer.getState().mode).toBeNull();
    session.update({ device: { ...DEVICE_DEFAULTS, profile: "off" } });
    expect(await session.obey({ action: "start", mode: "view" })).toBe("off");
  });

  it("lets go of the stage a moment after the last place closed", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      server.pick.mockResolvedValue(picked("builtin:halo"));
      const session = start();
      const leave = session.place(document.createElement("div"), "view");
      await until(() => stage()?.shows.length === 1);
      closeViz({ all: true });
      leave();
      expect(stage().disposed).toBe(false);
      await vi.advanceTimersByTimeAsync(2_000);
      expect(stage().disposed).toBe(true);
      expect(live.sharePageHub).toHaveBeenLastCalledWith(null);
      expect(live.liveMode).toHaveBeenLastCalledWith("off");
    } finally {
      vi.useRealTimers();
    }
  });
});
