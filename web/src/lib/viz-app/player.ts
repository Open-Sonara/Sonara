/**
 * Sonara Visualizer (Phase 44): the visualizer in the player, as the rest of the app sees it. Where the picture is open
 * (the full-screen player's view, immersive, ambient), what it shows and rests on, and how to open, close and steer it.
 *
 * This file loads with the app and holds nothing of the engine: the session (`./session.ts`, with the engine behind it)
 * comes with `import()` the first time somebody opens a picture, and writes what it does into this store, so menus and
 * buttons can say it without loading anything. See `contracts-host.md` (p44 folder) for the host API other pages use.
 * Not desktop-synced; no `next/*` imports.
 */
import { create } from "zustand";
import { useUiStore } from "@/stores/ui-store";
import type { CaptureSource } from "./capture/record";
import type { PresetRef } from "./types";

/** Where the picture can be. `view`: in the full-screen player instead of the artwork. */
export type VizPlace = "view" | "immersive" | "ambient";

/** Who asked for what shows: the person, or something that chose for them (reports and "keep my choice" care). */
export type VizCause = "person" | "rule" | "rotation" | "flow" | "theme" | "timeline" | "fallback";

/** What the picture rests on, for the chip and the info panel. */
export interface VizBasis {
  /** `live`: this browser hears it · `remote`: another device sends it · `stored`: the server's analysis of the file · `none`. */
  kind: "live" | "remote" | "stored" | "none";
  /** Why it isn't live: the live wire's codes (`embed`, `device`, `ios`, `not_started`, `silent` …), or null. */
  why: "embed" | "device" | "elsewhere" | "ios" | "no_web_audio" | "not_started" | "silent" | "failed" | "other" | null;
  /** A sentence for people when it isn't live (from the engine), or null. */
  reason: string | null;
  /** Something plays (here or on the device that holds playback). */
  playing: boolean;
  /** Live analysis runs but hears nothing. */
  silent: boolean;
  /** How many milliseconds the picture waits for the sound, and whether an earlier picture was asked for than possible. */
  delayMs: number;
  delayClamped: boolean;
  /** Beats and tempo are estimates (always, when there are any). */
  beats: "estimated" | "none";
  /** The device the music plays on, when it isn't this one. */
  device: string | null;
}

/** The preset on screen. */
export interface VizShown {
  ref: PresetRef | null;
  name: string;
  author: string;
  category: string;
  flashing: "none" | "mild" | "strong";
  motion: "still" | "low" | "medium" | "high";
  cause: VizCause;
}

export interface VizStageState {
  /** The engine's state: `stopped` means the lightweight picture runs instead of the preset. */
  state: "empty" | "starting" | "running" | "paused" | "still" | "stopped" | "disposed";
  backend: "webgl2" | "canvas2d" | "lite" | null;
  /** Why a preset was stopped or couldn't be shown: a sentence for people. */
  reason: string | null;
}

/**
 * One of the preset's own controls that moves something in the picture drawn now (a simpler scene without WebGL 2 has
 * fewer, the lightweight picture none). Numbers go from 0 to 1.
 */
export interface VizQuickControl {
  id: string;
  label: string;
  help: string | null;
  type: "number" | "boolean" | "choice" | "color";
  value: number | boolean | string;
  /** The default: the value as the preset was written. */
  initial: number | boolean | string;
  choices: { value: string; label: string }[];
}

/** A preset the person chose that needs a yes first (strong flashing on a device where nobody allowed it). */
export interface VizConsent {
  ref: PresetRef;
  name: string;
}

/** A visualizer timeline of the song that plays (`lib/viz-app/timelines/play.ts`). */
export interface VizTimelineRef {
  id: string;
  name: string;
  mine: boolean;
  sharedBy: string | null;
}

/** The timeline that plays with the song, and the ones the person could pick for this time (shared ones play only then). */
export interface VizTimelineInfo {
  trackId: string;
  playing: (VizTimelineRef & { chosen: boolean }) | null;
  offered: VizTimelineRef[];
}

/**
 * A module's visualizer on show instead of a preset: it draws by itself in its sandboxed frame (`ComponentFrame`) while
 * the stage rests. Chosen by the person and held like a preset they chose; its ref stays on this page (the server's refs
 * are presets', so what goes out says `preset_ref: null` for it).
 */
export interface VizModuleShown {
  /** `module:<module id>:<component id>`. */
  ref: string;
  moduleId: string;
  componentId: string;
  /** As the gallery named it; null after a reload, when the page's list of components names it. */
  title: string | null;
  moduleName: string | null;
}

const MODULE_REF = "module:";

/** The page's own ref of a module visualizer. */
export function moduleVizRef(moduleId: string, componentId: string): string {
  return `${MODULE_REF}${moduleId}:${componentId}`;
}

/** A module visualizer's ids from its ref, or null for anything else (presets' refs). */
export function parseModuleVizRef(ref: string | null | undefined): { moduleId: string; componentId: string } | null {
  if (!ref?.startsWith(MODULE_REF)) return null;
  const rest = ref.slice(MODULE_REF.length);
  const at = rest.indexOf(":");
  const moduleId = at > 0 ? rest.slice(0, at) : "";
  const componentId = at > 0 ? rest.slice(at + 1) : "";
  return moduleId && componentId && !componentId.includes(":") ? { moduleId, componentId } : null;
}

/** What a module visualizer hears of the music, in words (the gallery's cards, "About this picture"). */
export function hearsText(hears: "analysis" | "spectrum" | null): string {
  if (hears === "analysis") return "Hears the music: its loudness, spectrum and beats.";
  if (hears === "spectrum") return "Hears the music’s spectrum: 64 bands.";
  return "Doesn’t hear the music: it draws on its own.";
}

/** Where a picture can be drawn: the player's places, a page's preview, the settings' test. */
export type VizSurfacePlace = VizPlace | "preview" | "test";

export interface VizPlayerState {
  /** Where the picture is open, or null. */
  mode: VizPlace | null;
  /** Immersive or ambient were opened from the full-screen player's view: closing goes back there. */
  from: "view" | null;
  /** A workflow opened immersive mode; the browser lets only a click make it full screen. */
  needsClick: boolean;
  /** The session is being loaded (first open on this page). */
  loading: boolean;
  /** The session couldn't be loaded (offline before the files were there, a broken build): a sentence. */
  failed: string | null;
  shown: VizShown | null;
  stage: VizStageState | null;
  basis: VizBasis | null;
  /** "Why this preset?": the server's sentence for what it chose, or what this device decided. */
  why: string | null;
  /** Something the person should know about the last choice: a preset skipped, a collection that can't play here. */
  notice: string | null;
  /** Presets that stopped three times on this device and don't start by themselves (safe mode). */
  blocked: PresetRef[];
  consent: VizConsent | null;
  /** The picture's own copy of lyrics (immersive's L): the person's setting, changed for this session. */
  lyrics: boolean | null;
  /** The preset on screen shows lyrics: the page fetches them only then. */
  wantsLyrics: boolean;
  /** How many places on the page show the picture now (`VizSurface`): the page feeds the session while there are any. */
  hosts: number;
  /** The preset's controls that do something in the picture as drawn now. */
  quick: VizQuickControl[];
  /** Back in the view from immersive or ambient: the view gives the keyboard's focus to the button that opened it. */
  back: "immersive" | "ambient" | null;
  /** Timelines of the song that plays, or null before anything is known. */
  timeline: VizTimelineInfo | null;
  /** A module visualizer shows instead of the preset (which rests), or null. */
  module: VizModuleShown | null;
  /** The place the picture is drawn in now (the last one that opened): a module's frame shows only there. */
  top: VizSurfacePlace | null;
}

const INITIAL: VizPlayerState = {
  mode: null,
  from: null,
  needsClick: false,
  loading: false,
  failed: null,
  shown: null,
  stage: null,
  basis: null,
  why: null,
  notice: null,
  blocked: [],
  consent: null,
  lyrics: null,
  wantsLyrics: false,
  hosts: 0,
  quick: [],
  back: null,
  timeline: null,
  module: null,
  top: null,
};

export const useVizPlayer = create<VizPlayerState>()(() => ({ ...INITIAL }));

/** The session's part of the store, cleared when the picture closes. */
export function resetVizStatus(): void {
  const { mode, from, needsClick, loading, failed, hosts } = useVizPlayer.getState();
  useVizPlayer.setState({ ...INITIAL, mode, from, needsClick, loading, failed, hosts });
}

// --- the session, loaded on first use ------------------------------------------------------------------------------

type SessionModule = typeof import("./session");
let loading: Promise<SessionModule> | null = null;
let loaded: SessionModule | null = null;

/** The session's module; the engine comes with it. Loaded once; a failed load is tried again next time. */
export function loadVizSession(): Promise<SessionModule> {
  loading ??= import("./session").then(
    (module) => (loaded = module),
    (error: unknown) => {
      loading = null;
      throw error;
    },
  );
  return loading;
}

/** Whether the session's code is there already (it was opened once on this page). */
export function vizSessionLoaded(): boolean {
  return loading !== null;
}

// --- opening and closing ------------------------------------------------------------------------------------------

export interface OpenOptions {
  /** Show this preset (a person's choice unless `cause` says otherwise). */
  preset?: PresetRef;
  cause?: VizCause;
}

/** The view opened the full-screen player (it wasn't open): closing the view closes it again. */
let openedPlayer = false;

/** Opens the picture in a place (the device's choice when none is given), or moves it there without restarting. */
export function openViz(place: VizPlace = "view", options: OpenOptions = {}): void {
  const state = useVizPlayer.getState();
  const ui = useUiStore.getState();
  // Immersive and ambient lie over everything; coming from the full-screen player's view, they go back there.
  const from = place === "view" ? null : state.mode === "view" || (state.from === "view" && state.mode !== null) ? "view" : null;
  useVizPlayer.setState({ mode: place, from, needsClick: place === "immersive" ? state.needsClick : false });
  if (place === "view") {
    if (state.mode === null) openedPlayer = !ui.fullScreenPlayerOpen;
    if (!ui.fullScreenPlayerOpen) ui.setFullScreenPlayerOpen(true);
  } else if (ui.fullScreenPlayerOpen) ui.setFullScreenPlayerOpen(false);
  if (options.preset) void chooseVizPreset(options.preset, options.cause ?? "person");
}

/**
 * Closes the picture. From immersive or ambient that were opened in the view: back to the view. The full-screen player
 * closes with the view when the view opened it, unless `keepPlayer` (its own header's button brings the artwork back).
 */
export function closeViz(options: { all?: boolean; keepPlayer?: boolean } = {}): void {
  const { mode, from } = useVizPlayer.getState();
  if (mode === null) return;
  if (!options.all && mode !== "view" && from === "view") {
    useVizPlayer.setState({ mode: "view", from: null, needsClick: false, back: mode });
    useUiStore.getState().setFullScreenPlayerOpen(true);
    return;
  }
  useVizPlayer.setState({ mode: null, from: null, needsClick: false });
  // The artwork comes back where somebody was in the full-screen player already; the bar's button and V close it again.
  if (mode === "view" && openedPlayer && !options.keepPlayer && useUiStore.getState().fullScreenPlayerOpen) useUiStore.getState().setFullScreenPlayerOpen(false);
  openedPlayer = false;
}

/** The player's button and V: open in the place this device opens it, or close. */
export function toggleViz(place: VizPlace = "view", options: { keepPlayer?: boolean } = {}): void {
  if (useVizPlayer.getState().mode !== null) closeViz({ all: true, keepPlayer: options.keepPlayer });
  else openViz(place);
}

/** Shows a preset in the player's picture (opening the view first when it is closed). */
export async function chooseVizPreset(ref: PresetRef, cause: VizCause = "person"): Promise<void> {
  if (useVizPlayer.getState().mode === null) openViz("view");
  try {
    const { vizSession } = await loadVizSession();
    await vizSession().choose(ref, { cause, deliberate: cause === "person" });
  } catch {
    // The picture says what went wrong; the player never hears of it.
  }
}

/**
 * Shows a module's visualizer in the player's picture (opening the view first when it is closed), chosen by the person:
 * it holds like a preset they chose, until they choose something else.
 */
export async function chooseVizModule(stage: { module_id: string; component_id: string; title: string; module_name: string }): Promise<void> {
  if (useVizPlayer.getState().mode === null) openViz("view");
  try {
    const { vizSession } = await loadVizSession();
    await vizSession().chooseModule({ moduleId: stage.module_id, componentId: stage.component_id, title: stage.title, moduleName: stage.module_name });
  } catch {
    // As above: the picture says it.
  }
}

/** Plays a collection in the player's picture ("Play now" in the center): its first preset, then its order. */
export async function playVizCollection(id: string, cause: VizCause = "person"): Promise<void> {
  if (useVizPlayer.getState().mode === null) openViz("view");
  try {
    const { vizSession } = await loadVizSession();
    await vizSession().useCollection(id, cause);
  } catch {
    // As above: the picture says it.
  }
}

/**
 * Plays a timeline with the song this time (`null`: none this time), or goes back to what plays by itself (`undefined`).
 * Shared timelines play only like this.
 */
export async function chooseVizTimeline(id: string | null | undefined): Promise<void> {
  try {
    const { vizSession } = await loadVizSession();
    await vizSession().chooseTimeline(id);
  } catch {
    // Then what played goes on.
  }
}

/** What "Save a picture or clip" saves from (`openVizCapture`): the picture on screen now, or null. */
export function vizCaptureSource(): CaptureSource | null {
  try {
    return loaded?.vizSession().captureSource() ?? null;
  } catch {
    return null;
  }
}

/** A link in the picture to a page: the picture and the full-screen player make way for it. */
export function leaveVizForPage(): void {
  closeViz({ all: true, keepPlayer: true });
  if (useUiStore.getState().fullScreenPlayerOpen) useUiStore.getState().setFullScreenPlayerOpen(false);
}

// --- realtime events, for the session --------------------------------------------------------------------------------

/** A `visualizer` realtime event, or null after a reconnect (anything may have changed). */
export type VizEvent = { type: string; payload?: Record<string, unknown> | null } | null;
const eventListeners = new Set<(event: VizEvent) => void>();

/** Called by `./realtime.ts` for every event of the `visualizer` channel, and with null after a reconnect. */
export function heardVizEvent(event: VizEvent): void {
  for (const listener of [...eventListeners]) {
    try {
      listener(event);
    } catch {
      // One listener's trouble isn't the next one's.
    }
  }
}

export function onVizEvent(listener: (event: VizEvent) => void): () => void {
  eventListeners.add(listener);
  return () => eventListeners.delete(listener);
}
