import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useUiStore } from "@/stores/ui-store";
import { chipText } from "./chip";
import { fallbackRefs, holds, refusal, Rotation, SONARA_DEFAULT } from "./choice";
import { cachedDevice, DEVICE_DEFAULTS, keepDevice, proposeProfile, wakeLockSupport } from "./device";
import {
  closeViz,
  hearsText,
  heardVizEvent,
  leaveVizForPage,
  moduleVizRef,
  onVizEvent,
  openViz,
  parseModuleVizRef,
  resetVizStatus,
  toggleViz,
  useVizPlayer,
  type VizBasis,
  type VizEvent,
} from "./player";
import type { ResolvedCollection, ResolvedItem } from "./player-api";

const basis = (over: Partial<VizBasis> = {}): VizBasis => ({
  kind: "live",
  why: null,
  reason: null,
  playing: true,
  silent: false,
  delayMs: 0,
  delayClamped: false,
  beats: "estimated",
  device: null,
  ...over,
});
const running = { state: "running" as const, backend: "webgl2" as const, reason: null };

describe("the status chip", () => {
  it("says what the picture rests on, and never calls a calm picture analysis", () => {
    expect(chipText(basis(), running).label).toBe("Live");
    expect(chipText(basis(), running).detail).toContain("estimated");
    expect(chipText(basis({ delayMs: 180 }), running).detail).toContain("180 ms");
    expect(chipText(basis({ kind: "stored", reason: "The music video plays in its own player." }), running)).toMatchObject({ tone: "stored", label: "From stored analysis" });
    expect(chipText(basis({ kind: "remote", device: "Kitchen" }), running).label).toBe("Live from Kitchen");
    expect(chipText(basis({ silent: true }), running).label).toBe("Not reacting: no sound");
    expect(chipText(basis({ playing: false }), running).label).toBe("Nothing plays");
  });

  it("says why it doesn't react and what changes it", () => {
    const embed = chipText(basis({ kind: "none", why: "embed" }), running);
    expect(embed).toMatchObject({ tone: "quiet", label: "Not reacting: video player" });
    expect(embed.detail).toContain("go back to the audio");
    expect(chipText(basis({ kind: "none", why: "device", device: "Kitchen" }), running).label).toBe("Not reacting: plays on Kitchen");
    expect(chipText(basis({ kind: "none", why: "device", device: "Kitchen" }), running).detail).toContain("play the music on this device");
    expect(chipText(basis({ kind: "none", why: "not_started" }), running).detail).toContain("Press play");
    expect(chipText(basis({ kind: "none", why: "ios" }), running).label).toBe("Not reacting: no sound processing");
  });

  it("offers Try again for a stopped preset", () => {
    const stopped = chipText(basis(), { state: "stopped", backend: "lite", reason: "The preset stopped with an error." });
    expect(stopped).toEqual({ tone: "warning", label: "Lighter picture", detail: "The preset stopped with an error.", action: "retry" });
    expect(chipText(null, { state: "starting", backend: null, reason: null }).label).toBe("Starting");
  });
});

describe("choosing a preset", () => {
  it("keeps a person's choice as long as they said, a workflow's for one song", () => {
    expect(holds({ ref: "builtin:halo", cause: "person", trackId: "a", scope: "song" }, "a")).toBe(true);
    expect(holds({ ref: "builtin:halo", cause: "person", trackId: "a", scope: "song" }, "b")).toBe(false);
    expect(holds({ ref: "builtin:halo", cause: "person", trackId: "a", scope: "session" }, "b")).toBe(true);
    expect(holds({ ref: "builtin:halo", cause: "flow", trackId: "a", scope: "always" }, "b")).toBe(false);
    expect(holds(null, "a")).toBe(false);
  });

  it("falls back in the device's order, each once, ending with Sonara's own", () => {
    expect(fallbackRefs({ device: "builtin:halo", start: null, theme: "builtin:halo", last: "builtin:vinyl", server: "builtin:aurora" })).toEqual(["builtin:halo", "builtin:vinyl", "builtin:aurora"]);
    expect(fallbackRefs({})).toEqual([SONARA_DEFAULT]);
  });

  it("starts nothing strong without consent, and nothing automatic that stopped here or is switched off", () => {
    const allowed = { problematic: (ref: string) => ref === "builtin:bad", strongAllowed: false, disabledCategories: ["abstract"] };
    const calm = { flashing: "none" as const, category: "spectrum" };
    expect(refusal("builtin:bad", calm, "rotation", allowed)).toBe("problematic");
    expect(refusal("builtin:bad", calm, "person", allowed)).toBeNull();
    expect(refusal("builtin:x", { flashing: "strong", category: "spectrum" }, "person", allowed)).toBe("strong");
    expect(refusal("builtin:x", { flashing: "strong", category: "spectrum" }, "rule", { ...allowed, strongAllowed: true })).toBeNull();
    expect(refusal("builtin:x", { flashing: "none", category: "abstract" }, "rule", allowed)).toBe("category");
    expect(refusal("builtin:x", { flashing: "none", category: "abstract" }, "person", allowed)).toBeNull();
  });
});

const item = (ref: string, weight = 1): ResolvedItem => ({ ref, name: ref, category: "spectrum", flashing: "none", motion: "low", preview_url: null, weight, version: 1, requirements: {} });
const collection = (over: Partial<ResolvedCollection> = {}): ResolvedCollection => ({
  id: "c",
  name: "Evening",
  version: 1,
  order: "sequential",
  switch: { on: "track" },
  transition: null,
  items: [item("builtin:a"), item("builtin:b"), item("builtin:c")],
  skipped: [],
  ...over,
});

describe("taking turns", () => {
  it("goes in order and back", () => {
    const r = new Rotation(collection(), () => true);
    expect([r.advance()?.ref, r.advance()?.ref, r.advance()?.ref, r.advance()?.ref]).toEqual(["builtin:a", "builtin:b", "builtin:c", "builtin:a"]);
    expect(r.back()?.ref).toBe("builtin:c");
  });

  it("never shows the same one twice in a row at random, and leaves out what this device can't take", () => {
    const r = new Rotation(collection({ order: "random" }), (i) => i.ref !== "builtin:c", () => 0);
    expect(r.items.map((i) => i.ref)).toEqual(["builtin:a", "builtin:b"]);
    const seen = [r.advance()?.ref, r.advance()?.ref, r.advance()?.ref];
    expect(seen[0]).not.toBe(seen[1]);
    expect(seen[1]).not.toBe(seen[2]);
    expect(new Rotation(collection(), () => false).empty).toBe(true);
  });

  it("switches by time, or with the song when beats and quiet parts aren't known", () => {
    const facts = { trackChanged: false, elapsed: 0, beats: null, quietBegan: null };
    expect(new Rotation(collection({ switch: { on: "time", seconds: 60 } }), () => true).due({ ...facts, elapsed: 61 })).toBe(true);
    expect(new Rotation(collection({ switch: { on: "time", seconds: 60 } }), () => true).due({ ...facts, elapsed: 10 })).toBe(false);
    expect(new Rotation(collection({ switch: { on: "beat", beats: 32 } }), () => true).due({ ...facts, trackChanged: true })).toBe(true);
    expect(new Rotation(collection({ switch: { on: "beat", beats: 32 } }), () => true).due({ ...facts, beats: 40 })).toBe(true);
    expect(new Rotation(collection({ switch: { on: "quiet" } }), () => true).due(facts)).toBe(false);
  });
});

describe("this device", () => {
  it("keeps a copy and reads what it can of a broken one", () => {
    const store = new Map<string, string>();
    const storage = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v) };
    expect(cachedDevice(storage)).toEqual(DEVICE_DEFAULTS);
    keepDevice({ ...DEVICE_DEFAULTS, profile: "ultra", ambient: { ...DEVICE_DEFAULTS.ambient, clock: false } }, storage);
    expect(cachedDevice(storage)).toMatchObject({ profile: "ultra", ambient: { clock: false, dim: 0.5 } });
    store.set("sonara.visualizer.device", "{broken");
    expect(cachedDevice(storage)).toEqual(DEVICE_DEFAULTS);
  });

  it("proposes a profile by what was measured, not by the name of the graphics card", () => {
    const m = { fps: 60, frameMs: 3, gpuMs: 2, backend: "webgl2" as const, reduced: false, software: false };
    expect(proposeProfile(m)).toBe("high");
    expect(proposeProfile({ ...m, frameMs: 7 })).toBe("balanced");
    expect(proposeProfile({ ...m, fps: 30, frameMs: 20 })).toBe("low");
    expect(proposeProfile({ ...m, fps: 20, frameMs: 40 })).toBe("minimal");
    expect(proposeProfile({ ...m, fps: 9, frameMs: 90 })).toBe("battery");
    expect(proposeProfile({ ...m, software: true })).toBe("low");
    expect(proposeProfile({ ...m, backend: "lite" })).toBe("battery");
  });

  it("says why the screen can't be kept on over plain http", () => {
    const secure = window.isSecureContext;
    Object.defineProperty(window, "isSecureContext", { value: false, configurable: true });
    const answer = wakeLockSupport();
    Object.defineProperty(window, "isSecureContext", { value: secure, configurable: true });
    expect(answer.ok).toBe(false);
    expect(answer.ok ? "" : answer.reason).toContain("https");
  });
});

describe("opening and closing", () => {
  beforeEach(() => {
    useVizPlayer.setState({ mode: null, from: null, needsClick: false });
    useUiStore.getState().setFullScreenPlayerOpen(false);
  });
  afterEach(() => resetVizStatus());

  it("opens the view in the full-screen player, and closes it with it", () => {
    openViz("view");
    expect(useVizPlayer.getState().mode).toBe("view");
    expect(useUiStore.getState().fullScreenPlayerOpen).toBe(true);
    closeViz();
    expect(useVizPlayer.getState().mode).toBeNull();
    expect(useUiStore.getState().fullScreenPlayerOpen).toBe(false);
  });

  it("brings the artwork back from the full-screen player's own button, and the player stays", () => {
    toggleViz("view");
    expect(useUiStore.getState().fullScreenPlayerOpen).toBe(true);
    toggleViz("view", { keepPlayer: true });
    expect(useVizPlayer.getState().mode).toBeNull();
    expect(useUiStore.getState().fullScreenPlayerOpen).toBe(true);
  });

  it("leaves the full-screen player open when somebody was in it already", () => {
    useUiStore.getState().setFullScreenPlayerOpen(true);
    toggleViz("view");
    expect(useVizPlayer.getState().mode).toBe("view");
    toggleViz("view");
    expect(useVizPlayer.getState().mode).toBeNull();
    expect(useUiStore.getState().fullScreenPlayerOpen).toBe(true);
  });

  it("goes from the view into immersive and back to the view", () => {
    openViz("view");
    openViz("immersive");
    expect(useVizPlayer.getState()).toMatchObject({ mode: "immersive", from: "view" });
    expect(useUiStore.getState().fullScreenPlayerOpen).toBe(false);
    closeViz();
    expect(useVizPlayer.getState().mode).toBe("view");
    expect(useUiStore.getState().fullScreenPlayerOpen).toBe(true);
    closeViz({ all: true });
    expect(useVizPlayer.getState().mode).toBeNull();
  });

  it("toggles where the device opens it", () => {
    toggleViz("ambient");
    expect(useVizPlayer.getState()).toMatchObject({ mode: "ambient", from: null });
    toggleViz("ambient");
    expect(useVizPlayer.getState().mode).toBeNull();
  });

  it("makes way for a page that a link in the picture opens", () => {
    useUiStore.getState().setFullScreenPlayerOpen(true);
    openViz("view");
    openViz("immersive");
    leaveVizForPage();
    expect(useVizPlayer.getState().mode).toBeNull();
    expect(useUiStore.getState().fullScreenPlayerOpen).toBe(false);
  });

  it("passes the visualizer's realtime events on to the session, one listener's trouble not the next one's", () => {
    const heard: VizEvent[] = [];
    const stopBroken = onVizEvent(() => {
      throw new Error("broken");
    });
    const stop = onVizEvent((event) => heard.push(event));
    heardVizEvent({ type: "visualizer.settings.updated", payload: { what: "timelines" } });
    heardVizEvent(null);
    stop();
    stopBroken();
    heardVizEvent(null);
    expect(heard).toEqual([{ type: "visualizer.settings.updated", payload: { what: "timelines" } }, null]);
  });
});

describe("a module's visualizer", () => {
  it("has a ref of its own that stays on the page, and reads back only what it made", () => {
    expect(moduleVizRef("io.example.waves", "field")).toBe("module:io.example.waves:field");
    expect(parseModuleVizRef("module:io.example.waves:field")).toEqual({ moduleId: "io.example.waves", componentId: "field" });
    for (const not of [null, undefined, "", "builtin:halo", "io.example.waves:field", "module:", "module::field", "module:waves:", "module:waves:a:b"]) expect(parseModuleVizRef(not)).toBeNull();
  });

  it("says what it hears", () => {
    expect(hearsText("analysis")).toContain("beats");
    expect(hearsText("spectrum")).toContain("64 bands");
    expect(hearsText(null)).toContain("Doesn’t hear the music");
  });
});
