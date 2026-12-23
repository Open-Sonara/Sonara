import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Track } from "@/lib/player/types";

// --- stand-ins: a stage that records, a hub, the server and the live wire ---------------------------------------------------

interface FakeStage {
  element: HTMLCanvasElement;
  status: { state: string; backend: string | null; ref: string | null; name: string | null; problems: unknown[]; reason: string | null };
  document: unknown;
  shows: { ref: string; deliberate?: boolean; transition?: unknown; at?: string }[];
  attached: (HTMLElement | null)[];
  quality: unknown[];
  /** The numbers of a custom profile, beside `quality`. */
  custom: unknown[];
  safety: { flashing: string; brightness: number; intensity: number; motion: string }[];
  disposed: boolean;
  fail: Set<string>;
  onStatus: (status: FakeStage["status"]) => void;
  /** The controls that do something now (all of the document's when null). */
  only: string[] | null;
  moved: [string, unknown][];
  readonly controls: string[];
  /** What the session gave it: a timeline, and how the engine tells its choices. */
  setTimeline: ReturnType<typeof vi.fn>;
  setPalette: ReturnType<typeof vi.fn>;
  pause: ReturnType<typeof vi.fn>;
  resume: ReturnType<typeof vi.fn>;
  onChoice: (target: "preset" | "palette" | "transition", value: string) => void;
}

const made = vi.hoisted(() => ({ stages: [] as unknown[] }));

vi.mock("@/lib/visualizer/render/stage", () => ({
  NO_MEDIA: {},
  createStage: (_container: unknown, options: { onStatus: (s: unknown) => void; onChoice: (target: string, value: string) => void }) => {
    const stage: FakeStage & Record<string, unknown> = {
      element: document.createElement("canvas"),
      status: { state: "empty", backend: "webgl2", ref: null, name: null, problems: [], reason: null },
      document: null,
      shows: [],
      attached: [],
      quality: [],
      custom: [],
      safety: [],
      disposed: false,
      fail: new Set(),
      onStatus: options.onStatus,
      onChoice: options.onChoice,
      only: null,
      moved: [],
      get controls() {
        return stage.only ?? ((stage.document as { controls?: { id: string }[] } | null)?.controls ?? []).map((c) => c.id);
      },
      setControl: (id: string, value: unknown) => {
        stage.moved.push([id, value]);
        return true;
      },
      async show(doc: unknown, opts: { ref: string; deliberate?: boolean; transition?: unknown; at?: string }) {
        if (stage.fail.has(opts.ref)) return { shown: false, superseded: false, error: { code: "bad_shader", message: "The shader didn’t compile." }, notes: [], problems: [] };
        stage.document = doc;
        stage.shows.push({ ref: opts.ref, deliberate: opts.deliberate, transition: opts.transition, at: opts.at });
        stage.status = { ...stage.status, state: "running", ref: opts.ref };
        options.onStatus(stage.status);
        return { shown: true, superseded: false, error: null, notes: [], problems: [] };
      },
      update: vi.fn(async () => undefined),
      setQuality: (q: unknown, custom?: unknown) => {
        stage.quality.push(q);
        stage.custom.push(custom);
      },
      setAdaptive: vi.fn(),
      setSafety: (s: FakeStage["safety"][number]) => stage.safety.push(s),
      setBackend: vi.fn(async () => undefined),
      setPalette: vi.fn(),
      setMedia: vi.fn(),
      setTimeline: vi.fn(),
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
  position: 0 as number | null,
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
  contextPalette: vi.fn<(kind: string, id: string) => Promise<{ items: unknown[] }>>(async () => ({ items: [] })),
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
const timelineServer = vi.hoisted(() => ({ forTracks: vi.fn(), get: vi.fn() }));
vi.mock("./timelines/api", async (original) => ({ ...(await original<typeof import("./timelines/api")>()), timelinesApi: timelineServer }));
const trackGet = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/endpoints", async (original) => {
  const real = await original<typeof import("@/lib/api/endpoints")>();
  return { ...real, tracksApi: { ...real.tracksApi, get: trackGet } };
});
const openVideo = vi.hoisted(() => vi.fn());
vi.mock("@/lib/videos/switch", async (original) => ({ ...(await original<typeof import("@/lib/videos/switch")>()), openVideo }));
// jsdom can't read colors off a canvas: the theme's colors aren't what is tested here.
vi.mock("./palette", async (original) => ({ ...(await original<typeof import("./palette")>()), themeColors: () => null, coverColors: () => [] }));
vi.mock("./media", async (original) => ({ ...(await original<typeof import("./media")>()), stageFonts: async () => ({ display: "serif", body: "serif" }) }));

import { genreOf } from "@/lib/visualizer/scene/genres";
import { usePlayerStore } from "@/stores/player-store";
import { useVideoStore } from "@/stores/video-store";
import { DEVICE_DEFAULTS } from "./device";
import { closeViz, heardVizEvent, loadVizSession, openViz, useVizPlayer, vizCaptureSource } from "./player";
import { resetVizSession, transitionOf, vizSession } from "./session";
import type { VizQuality, VizSettings } from "./types";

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
  server.analysis.mockReset();
  server.resolved.mockReset();
  server.contextPalette.mockReset().mockResolvedValue({ items: [] });
  trackGet.mockReset();
  openVideo.mockReset();
  useVideoStore.setState({ active: null });
  hub.position = 0;
  timelineServer.forTracks.mockReset().mockResolvedValue({ items: [] });
  timelineServer.get.mockReset();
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

  it("still shows a preset when the song begins while it asks what to show (opened as the song started)", async () => {
    let answer: (value: unknown) => void = () => undefined;
    server.pick.mockImplementationOnce(() => new Promise((done) => (answer = done))).mockResolvedValue(picked("builtin:halo"));
    const session = vizSession();
    session.update({ settings, device: DEVICE_DEFAULTS, track: null, on: true });
    openViz("view");
    session.place(document.createElement("div"), "view");
    await until(() => server.pick.mock.calls.length === 1);
    expect(server.pick.mock.calls[0][0]).toMatchObject({ track_id: null });
    // The song arrives while the server still thinks about "no song"; its answer comes after.
    session.update({ track: track("t1") });
    await settle();
    answer(picked("builtin:vinyl"));
    await until(() => stage()?.shows.length === 1);
    expect(stage().shows.map((s) => s.ref)).toEqual(["builtin:halo"]);
    expect(server.pick.mock.calls.at(-1)?.[0]).toMatchObject({ track_id: "t1" });
    expect(useVizPlayer.getState().shown?.ref).toBe("builtin:halo");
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

  it("lends what is on screen to “Save a picture or clip”, and rests while a clip records", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    session.place(document.createElement("div"), "view", { top: 40, right: 0, bottom: 0, left: 0 });
    await until(() => stage()?.shows.length === 1);
    await loadVizSession();
    const source = vizCaptureSource()!;
    expect(source).toMatchObject({ preset: { ref: "builtin:halo" }, title: "Song t1", backend: "auto", lite: null, timeline: null });
    expect(source.preset?.doc).toBe(stage().document);
    expect(source.stage).toBe(stage());
    // A saved picture has no controls over it.
    expect(source.media.insets).toEqual({ top: 0, right: 0, bottom: 0, left: 0 });
    expect(source.safety).toMatchObject({ flashing: "standard" });
    const wake = source.rest!();
    expect(stage().pause).toHaveBeenCalledTimes(1);
    wake();
    expect(stage().resume).toHaveBeenCalled();
    // The lightweight picture can't be saved: the dialog says why.
    const s = stage();
    s.status = { ...s.status, backend: "lite", lite: "This browser draws without a graphics card." } as FakeStage["status"];
    expect(session.captureSource()?.lite).toBe("This browser draws without a graphics card.");
    s.status = { ...s.status, backend: "lite", lite: null, state: "stopped", reason: "The preset stopped with an error." } as FakeStage["status"];
    expect(session.captureSource()?.lite).toBe("The preset stopped with an error.");
  });
});

// --- timelines ------------------------------------------------------------------------------------------------------------

const ref = (id: string, name: string, mine = true, sharedBy: string | null = null) => ({ id, name, mine, shared_by: sharedBy, enabled: mine, needs_check: false, flashing: "none", version: 1 });
const timelineDoc = (...keys: [number, string][]) => ({
  format: "sonara.visualizer.timeline",
  version: 1,
  meta: { name: "T", description: "", author: "", license: "" },
  recording: { title: "Song", artist: "Signal Garden", duration: 40 },
  markers: [],
  tracks: [{ id: "p", target: "preset", enabled: true, keys: keys.map(([time, value]) => ({ time, value, ease: "hold" })) }],
});
const detail = (id: string, name: string, doc: ReturnType<typeof timelineDoc>, mine = true, sharedBy: string | null = null) => ({ ...ref(id, name, mine, sharedBy), shared_by: sharedBy, document: doc });

describe("timelines in the player's picture", () => {
  it("shows the song's timeline before rules, follows it by position and never goes over the person's choice", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const doc = timelineDoc([0, "builtin:vinyl"], [20, "builtin:minimal"]);
    timelineServer.forTracks.mockResolvedValue({ items: [{ track_id: "t1", plays: "tl1", timelines: [ref("tl1", "Build-up")] }] });
    timelineServer.get.mockResolvedValue(detail("tl1", "Build-up", doc));
    const session = vizSession();
    session.update({ upcoming: ["t2", "t3"] });
    start();
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    // Asked once for the queue from this song on; the timeline's preset comes before the rule's.
    expect(timelineServer.forTracks).toHaveBeenCalledWith(["t1", "t2", "t3"]);
    expect(stage().shows[0].ref).toBe("builtin:vinyl");
    expect(stage().setTimeline).toHaveBeenLastCalledWith(doc);
    expect(live.liveReport).toHaveBeenCalledWith(expect.objectContaining({ event: "started", preset_ref: "builtin:vinyl", cause: "timeline" }));
    expect(useVizPlayer.getState().why).toBe("Your timeline “Build-up” chose it for this song at 0:00. A preset you choose yourself comes first.");
    expect(useVizPlayer.getState().timeline).toEqual({ trackId: "t1", playing: { id: "tl1", name: "Build-up", mine: true, sharedBy: null, chosen: false }, offered: [] });
    // The engine reaches the next key.
    hub.position = 21;
    stage().onChoice("transition", "wipe");
    stage().onChoice("preset", "builtin:minimal");
    await until(() => stage().shows.at(-1)?.ref === "builtin:minimal");
    expect(stage().shows.at(-1)?.transition).toEqual({ type: "wipe", duration: 1.2 });
    expect(useVizPlayer.getState().why).toContain("at 0:20");
    // The person's choice comes first; the timeline's next word doesn't change it.
    await session.choose("builtin:aurora");
    stage().onChoice("preset", "builtin:vinyl");
    await settle();
    await settle();
    expect(stage().shows.at(-1)?.ref).toBe("builtin:aurora");
  });

  it("plays a shared timeline only when picked, and asks again when a timeline changed elsewhere", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const doc = timelineDoc([0, "builtin:vinyl"]);
    timelineServer.forTracks.mockResolvedValue({ items: [{ track_id: "t1", plays: null, timelines: [ref("tl2", "Night drive", false, "Sam")] }] });
    timelineServer.get.mockResolvedValue(detail("tl2", "Night drive", doc, false, "Sam"));
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    expect(stage().shows[0].ref).toBe("builtin:halo");
    expect(timelineServer.get).not.toHaveBeenCalled();
    expect(useVizPlayer.getState().timeline).toMatchObject({ playing: null, offered: [{ id: "tl2", name: "Night drive", mine: false, sharedBy: "Sam" }] });
    await session.chooseTimeline("tl2");
    await until(() => stage().shows.at(-1)?.ref === "builtin:vinyl");
    expect(useVizPlayer.getState().timeline?.playing).toMatchObject({ id: "tl2", chosen: true });
    expect(useVizPlayer.getState().why).toBe("The timeline “Night drive” that Sam shares chose it for this song at 0:00. A preset you choose yourself comes first.");
    // Not this time: the usual order again.
    await session.chooseTimeline(null);
    await until(() => stage().shows.at(-1)?.ref === "builtin:halo");
    expect(stage().setTimeline).toHaveBeenLastCalledWith(null);
    const asked = timelineServer.forTracks.mock.calls.length;
    heardVizEvent({ type: "visualizer.settings.updated", payload: { what: "timelines", timeline_id: "tl2" } });
    await until(() => timelineServer.forTracks.mock.calls.length === asked + 1);
    heardVizEvent({ type: "visualizer.settings.updated", payload: { what: "rules" } });
    await settle();
    expect(timelineServer.forTracks).toHaveBeenCalledTimes(asked + 1);
  });

  it("takes the timeline's colors, unless the person locked theirs", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const doc = { ...timelineDoc([0, "builtin:vinyl"]), tracks: [...timelineDoc([0, "builtin:vinyl"]).tracks, { id: "c", target: "palette", enabled: true, keys: [{ time: 0, value: "#112233,#445566", ease: "hold" }] }] };
    timelineServer.forTracks.mockResolvedValue({ items: [{ track_id: "t1", plays: "tl1", timelines: [ref("tl1", "Colors")] }] });
    timelineServer.get.mockResolvedValue(detail("tl1", "Colors", doc as ReturnType<typeof timelineDoc>));
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    stage().onChoice("palette", "#112233,#445566");
    expect(stage().setPalette).toHaveBeenLastCalledWith(expect.objectContaining({ source: "custom", colors: ["#112233", "#445566"] }), expect.anything());
    session.update({ settings: { ...settings, palette: { ...settings.palette, locked: true } } });
    expect(stage().setPalette.mock.lastCall?.[0]).not.toMatchObject({ colors: ["#112233", "#445566"] });
  });
});

// --- what rules, collections and themes ask for -------------------------------------------------------------------------

const item = (ref: string) => ({ ref, name: ref, category: "spectrum", flashing: "none", motion: "low", preview_url: null, weight: 1, version: 1, requirements: {} });
const collectionOf = (on: string, extra: { seconds?: number; beats?: number } = {}) => ({
  id: "c1",
  name: "Night set",
  version: 1,
  order: "sequential",
  switch: { on, ...extra },
  transition: null,
  items: [item("builtin:halo"), item("builtin:vinyl")],
  skipped: [],
});
const fromCollection = () => ({ ...picked("builtin:halo", "rotation"), preset: null, collection: { id: "c1", name: "Night set", version: 1 } });
const storedAnalysis = (beats: number[], sections: { start: number; end: number; kind: string; energy: number }[] = []) => ({
  format: "sonara.visualizer.analysis",
  version: 1,
  fps: 10,
  frames: 400,
  bands: new Uint8Array(400 * 16),
  levels: new Uint8Array(400),
  beats,
  sections,
});
const byRule = (mode: "ambient" | "video" | null, ref = "builtin:halo") => ({ ...picked(ref), mode, rule: { id: "r1", name: "Late nights" }, reason: "Your rule “Late nights” chose it." });

describe("a rule's mode", () => {
  it("moves an open picture into ambient mode, says so, and back with a song the rule doesn't fit", async () => {
    server.pick.mockImplementation(async (body: { track_id: string }) => (body.track_id === "t1" ? byRule("ambient") : picked("builtin:vinyl")));
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => useVizPlayer.getState().mode === "ambient");
    await until(() => stage()?.shows.length === 1);
    expect(useVizPlayer.getState().why).toBe("Your rule “Late nights” chose it. The rule “Late nights” shows it in ambient mode.");
    session.update({ track: track("t2") });
    await until(() => useVizPlayer.getState().mode === "view");
    await until(() => stage().shows.at(-1)?.ref === "builtin:vinyl");
    expect(useVizPlayer.getState().why).toBe("A rule chose builtin:vinyl.");
  });

  it("never opens a picture by itself: a page's own picture stays where it is", async () => {
    server.pick.mockResolvedValue(byRule("ambient"));
    const session = vizSession();
    session.update({ settings, device: DEVICE_DEFAULTS, track: track("t1"), on: true });
    session.place(document.createElement("div"), "view");
    await until(() => Boolean(stage()));
    session.update({ track: track("t2") });
    await until(() => stage().shows.length === 1);
    await settle();
    expect(useVizPlayer.getState().mode).toBeNull();
  });

  it("lets the song's music video take the picture's place only where it takes over while the song plays on", async () => {
    const link = { id: "v1", status: "confirmed", is_default: true } as never;
    server.pick.mockImplementation(async (body: { track_id: string }) => byRule("video", body.track_id === "t1" ? "builtin:halo" : "builtin:vinyl"));
    usePlayerStore.setState({ isPlaying: true });
    try {
      const session = start();
      session.update({ video: { trackId: "t1", link, handoff: false } });
      session.place(document.createElement("div"), "view");
      await until(() => stage()?.shows.length === 1);
      await settle();
      // Opening it here would pause the song first: the picture stays.
      expect(openVideo).not.toHaveBeenCalled();
      expect(useVizPlayer.getState().mode).toBe("view");
      expect(useVizPlayer.getState().why).toBe("Your rule “Late nights” chose it.");
      session.update({ track: track("t2"), video: { trackId: "t2", link, handoff: true } });
      await until(() => openVideo.mock.calls.length === 1);
      expect(openVideo).toHaveBeenCalledWith("t2", link);
      expect(useVizPlayer.getState().mode).toBeNull();
      // The video is done: the picture comes back, and the rule doesn't send it away again for the same song.
      useVideoStore.setState({ active: { trackId: "t2", link, startS: 0, seamless: true } as never });
      useVideoStore.setState({ active: null });
      expect(useVizPlayer.getState().mode).toBe("view");
      await settle();
      await settle();
      expect(openVideo).toHaveBeenCalledTimes(1);
    } finally {
      usePlayerStore.setState({ isPlaying: false });
    }
  });
});

describe("collections on beats and quiet parts", () => {
  it("switches after the collection's number of beats, on a beat, counted on the song's stored analysis", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      server.pick.mockResolvedValue(fromCollection());
      server.resolved.mockResolvedValue(collectionOf("beat", { beats: 4 }));
      server.analysis.mockResolvedValue(storedAnalysis([0.5, 1, 1.5, 2, 2.5, 3]));
      hub.position = 0;
      const session = start();
      session.update({ capabilities: { stored_analysis: true } as never });
      session.place(document.createElement("div"), "view");
      await until(() => stage()?.shows.length === 1);
      expect(stage().shows[0].ref).toBe("builtin:halo");
      await vi.advanceTimersByTimeAsync(1_000);
      await until(() => server.analysis.mock.calls.length === 1);
      await settle();
      hub.position = 1;
      await vi.advanceTimersByTimeAsync(1_000);
      expect(stage().shows).toHaveLength(1);
      hub.position = 2;
      await vi.advanceTimersByTimeAsync(1_000);
      await until(() => stage().shows.length === 2);
      expect(stage().shows[1]).toMatchObject({ ref: "builtin:vinyl", at: "beat" });
      // A person's own choice switches at once.
      await session.choose("builtin:aurora");
      expect(stage().shows.at(-1)).toMatchObject({ ref: "builtin:aurora", at: undefined });
    } finally {
      vi.useRealTimers();
    }
  });

  it("switches at the first quiet part, and with the next song when the song's analysis isn't there", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      server.pick.mockResolvedValue(fromCollection());
      server.resolved.mockResolvedValue(collectionOf("quiet", { seconds: 0 }));
      server.analysis.mockImplementation(async (trackId: string) => {
        if (trackId === "t1") return storedAnalysis([], [{ start: 0, end: 1.5, kind: "section", energy: 0.8 }, { start: 1.5, end: 3, kind: "quiet", energy: 0.1 }]);
        throw new Error("offline");
      });
      hub.position = 0;
      const session = start();
      session.update({ capabilities: { stored_analysis: true } as never });
      session.place(document.createElement("div"), "view");
      await until(() => stage()?.shows.length === 1);
      await vi.advanceTimersByTimeAsync(1_000);
      await until(() => server.analysis.mock.calls.length === 1);
      await settle();
      hub.position = 1;
      await vi.advanceTimersByTimeAsync(1_000);
      expect(stage().shows).toHaveLength(1);
      hub.position = 2;
      await vi.advanceTimersByTimeAsync(1_000);
      await until(() => stage().shows.length === 2);
      // No beats in this analysis: at once.
      expect(stage().shows[1]).toMatchObject({ ref: "builtin:vinyl", at: undefined });
      // Without an analysis the quiet parts aren't known: the next one comes with the next song.
      session.update({ track: track("t2") });
      await until(() => stage().shows.length === 3);
      expect(stage().shows[2].ref).toBe("builtin:halo");
      hub.position = 0;
      await vi.advanceTimersByTimeAsync(3_000);
      expect(stage().shows).toHaveLength(3);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("colors that need more than the song", () => {
  it("colors “by the song's genre” with its genres, also when a rule or a workflow asks for them", async () => {
    trackGet.mockResolvedValue({ id: "t1", genres: [{ id: "g1", name: "Jazz" }] });
    server.pick.mockResolvedValue({ ...picked("builtin:halo"), palette: { source: "genre", colors: [] }, palette_from: "rule" });
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    await until(() => Boolean(stage().setPalette.mock.lastCall?.[1]?.genre));
    expect(trackGet).toHaveBeenCalledWith("t1");
    expect(stage().setPalette.mock.lastCall?.[0]).toMatchObject({ source: "genre" });
    expect(stage().setPalette.mock.lastCall?.[1].genre).toEqual([...genreOf(["Jazz"])!.colors]);
    // A workflow's genre colors for the next song: asked for once for it.
    server.pick.mockResolvedValue(picked("builtin:vinyl"));
    trackGet.mockResolvedValue({ id: "t2", genres: [{ id: "g2", name: "Ambient" }] });
    session.update({ track: track("t2") });
    await until(() => stage().shows.at(-1)?.ref === "builtin:vinyl");
    expect(await session.obey({ action: "palette", source: "genre", behavior: "fixed" })).toBe("done");
    await until(() => trackGet.mock.calls.some(([id]) => id === "t2"));
    await until(() => stage().setPalette.mock.lastCall?.[1]?.genre?.[0] === genreOf(["Ambient"])?.colors[0]);
    expect(stage().setPalette.mock.lastCall?.[0]).toMatchObject({ source: "genre" });
  });

  it("colors “from the playlist or collection that plays” with its cover's colors", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    server.contextPalette.mockImplementation(async (kind: string, id: string) => ({ items: [{ kind, id, basis: "covers", primary: kind === "playlist" ? "#aa0000" : "#00aa00", vivid: null, palette: ["#0000aa"] }] }));
    const session = vizSession();
    session.update({ settings: { ...settings, palette: { ...settings.palette, source: "playlist" } }, device: DEVICE_DEFAULTS, track: track("t1"), on: true, context: { type: "playlist", id: "p1" } });
    openViz("view");
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    await until(() => Boolean(stage().setPalette.mock.lastCall?.[1]?.playlist));
    expect(server.contextPalette).toHaveBeenCalledWith("playlist", "p1");
    expect(stage().setPalette.mock.lastCall?.[1].playlist).toEqual(["#aa0000", "#0000aa"]);
    session.update({ context: { type: "album", id: "al1" } });
    await until(() => stage().setPalette.mock.lastCall?.[1]?.playlist?.[0] === "#00aa00");
    expect(server.contextPalette).toHaveBeenLastCalledWith("album", "al1");
    // Search results and the library have no cover of their own: the song's colors then.
    session.update({ context: { type: "search", id: "q" } });
    expect(server.contextPalette).toHaveBeenCalledTimes(2);
    expect(stage().setPalette.mock.lastCall?.[1].playlist).toBeNull();
  });
});

describe("this device's quality and the theme's transition", () => {
  it("hands every number of a custom profile to the engine", async () => {
    const quality: VizQuality = { max_fps: 50, scale: 0.8, max_ratio: 2.5, max_pixels: 4_200_000, particles: 9000, texture_size: 4096, shader_steps: 1.25, effects: 2, fft_size: 8192, analysis_rate: 90, antialias: false, detail_3d: 0.5, live_transitions: false };
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    session.update({ device: { ...DEVICE_DEFAULTS, profile: "custom", quality } });
    expect(stage().quality.at(-1)).toBe("custom");
    expect(stage().custom.at(-1)).toEqual({
      maxFps: 50,
      scale: 0.8,
      maxRatio: 2.5,
      maxPixels: 4_200_000,
      particles: 9000,
      textureSize: 4096,
      shaderSteps: 1.25,
      effects: 2,
      fftSize: 8192,
      analysisRate: 90,
      antialias: false,
      detail3d: 0.5,
      liveTransitions: false,
    });
  });

  it("takes a transition by name, as rules and themes give it, with the catalog's length", async () => {
    expect(transitionOf("blinds")).toEqual({ type: "blinds", duration: 1.5 });
    expect(transitionOf("cut")).toEqual({ type: "cut", duration: 0 });
    expect(transitionOf({ type: "dissolve", duration: 3 })).toEqual({ type: "dissolve", duration: 3 });
    expect(transitionOf({ type: "dissolve" })).toEqual({ type: "dissolve", duration: 1.5 });
    expect(transitionOf({ type: "dissolve", duration: -1 })).toEqual({ type: "dissolve", duration: 1.5 });
    for (const nothing of [null, undefined, "", { duration: 2 }]) expect(transitionOf(nothing)).toBeUndefined();
    // The theme's preset, when nothing else chose, comes with the theme's transition.
    server.pick.mockRejectedValue(new Error("offline"));
    const session = vizSession();
    session.update({
      settings,
      device: DEVICE_DEFAULTS,
      track: track("t1"),
      on: true,
      capabilities: { stored_analysis: false, theme: { theme: "dusk", preset: "builtin:vinyl", suggested: null, palette: null, transition: "circle" } } as never,
    });
    openViz("view");
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    expect(stage().shows[0]).toMatchObject({ ref: "builtin:vinyl", transition: { type: "circle", duration: 1.5 } });
    expect(useVizPlayer.getState().why).toBe("No rule, timeline or collection chose one for this song, so this device’s usual preset shows.");
    // A rule's, by name too.
    server.pick.mockResolvedValue({ ...picked("builtin:halo"), transition: "diagonal" });
    session.update({ track: track("t2") });
    await until(() => stage().shows.length === 2);
    expect(stage().shows[1]).toMatchObject({ ref: "builtin:halo", transition: { type: "diagonal", duration: 1.5 } });
  });
});

describe("a module's visualizer in the picture", () => {
  const waves = { moduleId: "io.example.waves", componentId: "field", title: "Wave field", moduleName: "Waves" };
  const WAVES = "module:io.example.waves:field";

  it("shows instead of the preset while the stage rests, tells others of no preset, and a preset brings the stage back", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    live.livePreset.mockClear();
    live.liveReport.mockClear();
    stage().pause.mockClear();
    stage().resume.mockClear();
    expect(await session.chooseModule(waves)).toBe("done");
    expect(stage().pause).toHaveBeenCalled();
    expect(stage().resume).not.toHaveBeenCalled();
    expect(useVizPlayer.getState().module).toEqual({ ref: WAVES, ...waves });
    expect(useVizPlayer.getState().why).toBe("You chose it.");
    expect(useVizPlayer.getState().quick).toEqual([]);
    // The server's refs are presets': live and reports carry none for it.
    expect(live.livePreset).toHaveBeenCalledWith(null);
    expect(live.liveReport).toHaveBeenCalledWith(expect.objectContaining({ event: "preset", preset_ref: null, previous_preset_ref: "builtin:halo", cause: "person" }));
    expect(JSON.stringify(live.liveReport.mock.calls)).not.toContain("io.example.waves");
    // Nothing of a sandboxed frame can be saved, and the label names it.
    expect(session.captureSource()).toBeNull();
    expect(session.label()).toContain("Wave field");
    // Choosing it again changes nothing.
    expect(await session.chooseModule(waves)).toBe("done");
    expect(live.liveReport).toHaveBeenCalledTimes(1);
    // A preset: the stage draws again with it, at once.
    expect(await session.choose("builtin:minimal")).toBe("done");
    expect(stage().resume).toHaveBeenCalledTimes(1);
    expect(useVizPlayer.getState().module).toBeNull();
    expect(stage().shows.at(-1)).toMatchObject({ ref: "builtin:minimal", deliberate: true });
    expect(live.liveReport).toHaveBeenLastCalledWith(expect.objectContaining({ event: "preset", preset_ref: "builtin:minimal", previous_preset_ref: null }));
    expect(made.stages).toHaveLength(1);
  });

  it("is held like the person's choice: rules and the song's timeline don't take its place, and it comes back on this device", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    timelineServer.forTracks.mockResolvedValue({ items: [{ track_id: "t1", plays: "tl1", timelines: [ref("tl1", "Build-up")] }] });
    timelineServer.get.mockResolvedValue(detail("tl1", "Build-up", timelineDoc([0, "builtin:vinyl"], [20, "builtin:minimal"])));
    const session = start();
    session.update({ settings: { ...settings, keep_choice: "always" } });
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    expect(stage().shows[0].ref).toBe("builtin:vinyl");
    await session.chooseModule(waves);
    // The song's timeline reaches its next key: the module stays.
    hub.position = 21;
    stage().onChoice("preset", "builtin:minimal");
    await settle();
    await settle();
    expect(stage().shows).toHaveLength(1);
    expect(useVizPlayer.getState().module?.ref).toBe(WAVES);
    // The next song's rule doesn't either.
    server.pick.mockResolvedValue(picked("builtin:aurora"));
    session.update({ track: track("t2") });
    await settle();
    await settle();
    expect(stage().shows).toHaveLength(1);
    expect(useVizPlayer.getState().module?.ref).toBe(WAVES);
    expect(JSON.parse(localStorage.getItem("sonara.visualizer.held") ?? "{}")).toMatchObject({ ref: WAVES, cause: "person", scope: "always" });
    // Another time on this device: it shows again, before anything is drawn on the stage.
    closeViz({ all: true });
    resetVizSession();
    useVizPlayer.setState({ module: null });
    const again = start("t3");
    again.place(document.createElement("div"), "view");
    await until(() => useVizPlayer.getState().module?.ref === WAVES);
    expect(stage().pause).toHaveBeenCalled();
    expect(stage().shows).toHaveLength(0);
    expect(live.liveReport).toHaveBeenLastCalledWith(expect.objectContaining({ event: "started", preset_ref: null, cause: "person" }));
  });

  it("lets the usual order choose again when the choice ends with the song, and a rule's late answer doesn't take its place", async () => {
    let answer: (value: unknown) => void = () => undefined;
    server.pick.mockReturnValue(new Promise((done) => (answer = done)));
    const session = start();
    session.place(document.createElement("div"), "view");
    await until(() => server.pick.mock.calls.length === 1);
    // Chosen while the server still thinks about the song.
    await session.chooseModule(waves);
    answer(picked("builtin:halo"));
    await settle();
    await settle();
    expect(stage().shows).toHaveLength(0);
    expect(useVizPlayer.getState().module?.ref).toBe(WAVES);
    // "For this song": the next one's rule chooses, on the stage again.
    stage().resume.mockClear();
    server.pick.mockResolvedValue(picked("builtin:vinyl"));
    session.update({ track: track("t2") });
    await until(() => stage().shows.at(-1)?.ref === "builtin:vinyl");
    expect(useVizPlayer.getState().module).toBeNull();
    expect(stage().resume).toHaveBeenCalled();
  });

  it("started from the gallery before any picture was drawn, holds for the song that plays, also in immersive", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = vizSession();
    session.update({ settings, device: DEVICE_DEFAULTS, track: track("t1"), on: true });
    openViz("view");
    // Before any place asked for the picture: what the gallery's Start does.
    expect(await session.chooseModule(waves)).toBe("done");
    expect(JSON.parse(JSON.stringify(useVizPlayer.getState().module))).toMatchObject({ ref: WAVES });
    session.place(document.createElement("div"), "view");
    openViz("immersive");
    session.place(document.createElement("div"), "immersive");
    await settle();
    await settle();
    expect(useVizPlayer.getState().module?.ref).toBe(WAVES);
    expect(useVizPlayer.getState().top).toBe("immersive");
    expect(stage().shows).toHaveLength(0);
    // The same song again (a seek, the player telling it twice) changes nothing; the next song ends the choice.
    session.update({ track: track("t1") });
    await settle();
    expect(useVizPlayer.getState().module?.ref).toBe(WAVES);
    session.update({ track: track("t2") });
    await until(() => stage().shows.at(-1)?.ref === "builtin:halo");
    expect(useVizPlayer.getState().module).toBeNull();
  });

  it("gives way when its module goes away, and isn't shown when it isn't there", async () => {
    server.pick.mockResolvedValue(picked("builtin:halo"));
    const session = start();
    session.update({ modules: [WAVES] });
    session.place(document.createElement("div"), "view");
    await until(() => stage()?.shows.length === 1);
    stage().pause.mockClear();
    stage().resume.mockClear();
    expect(await session.chooseModule({ ...waves, componentId: "other" })).toBe("not_found");
    expect(useVizPlayer.getState().module).toBeNull();
    expect(stage().pause).not.toHaveBeenCalled();
    expect(await session.chooseModule(waves)).toBe("done");
    // The module is switched off (or custom components are): the stage draws again, with a sentence.
    session.update({ modules: [] });
    expect(useVizPlayer.getState().module).toBeNull();
    expect(stage().resume).toHaveBeenCalledTimes(1);
    expect(useVizPlayer.getState().notice).toContain("module visualizer went away");
    expect(localStorage.getItem("sonara.visualizer.held")).toBeNull();
  });

  it("doesn't start while the picture is off on this device", async () => {
    const session = start();
    session.update({ device: { ...DEVICE_DEFAULTS, profile: "off" } });
    expect(await session.chooseModule(waves)).toBe("off");
    expect(useVizPlayer.getState().module).toBeNull();
  });
});
