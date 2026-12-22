/**
 * Sonara Visualizer (Phase 44): the player's picture. One stage for the page that moves between the places it can be
 * shown in (the full-screen player's view, immersive, ambient, a preview in the center, the settings' test) without
 * starting again, fed with what plays, showing the right preset, telling other devices what it shows, and taking the
 * commands of workflows.
 *
 * Loaded with `import()` the first time somebody opens a picture (`./player.ts`); the engine comes with it. It reads the
 * player's stores and `readPosition()` and never writes to them: nothing here plays, pauses, seeks or mutes anything, and
 * every call into it from the app is caught, so a picture that fails ends as a simpler picture and a sentence.
 * Not desktop-synced; no `next/*` imports.
 */
import { isApiError } from "@/lib/api/errors";
import type { Lyrics } from "@/lib/api/types";
import type { LyricsPrefs } from "@/lib/player/lyrics-display";
import { analysisSupport, NO_SOUND_PROCESSING, NO_WEB_AUDIO } from "@/lib/player/analysis-tap";
import type { PlaybackContext, Track } from "@/lib/player/types";
import { onVideoPicture, stageVideo, videoPicture } from "@/lib/videos/video-picture";
import { parseStored } from "@/lib/visualizer/analysis/codec";
import type { AnalysisHub } from "@/lib/visualizer/analysis/hub";
import { createStoredSource, type StoredSource } from "@/lib/visualizer/analysis/sources/stored";
import { BUILTIN, loadBuiltin } from "@/lib/visualizer/presets/index";
import type { ProfileId, QualitySettings } from "@/lib/visualizer/render/quality";
import { cleanSafety, type SafetySettings } from "@/lib/visualizer/render/safety-settings";
import { createStage, NO_MEDIA, type Stage, type StageStatus } from "@/lib/visualizer/render/stage";
import type { Insets, StageMedia } from "@/lib/visualizer/render/types";
import { Watchdog } from "@/lib/visualizer/render/watchdog";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { applyControls, controlValue } from "@/lib/visualizer/scene/controls";
import { targetIn } from "@/lib/visualizer/scene/live";
import { resolvePalette } from "@/lib/visualizer/scene/palette";
import type { ParamValue } from "@/lib/visualizer/scene/schema";
import type { PaletteSpec, PresetDocument, TransitionSpec } from "@/lib/visualizer/scene/types";
import { vizApi } from "./api";
import { fallbackRefs, type Held, holds, refusal, refusalText, Rotation } from "./choice";
import type { VizCommand, VizCommandResult } from "./commands";
import { cachedDevice, keepDevice, type Measured, proposeProfile } from "./device";
import { dress, wishesOf } from "./dress";
import { pageHub } from "./hub";
import { livePalette, livePerformance, livePreset, liveMode, liveReport, sharePageHub } from "./live/player";
import type { Report } from "./live/protocol";
import { stageFonts, stageLyrics } from "./media";
import { type CoverColors, coverColors, paletteInputs, personPalette, themeColors } from "./palette";
import { isAnalysis, isPending, type PickAnswer, playerApi, type ResolvedCollection, type VizCapabilitiesAnswer } from "./player-api";
import { resetVizStatus, useVizPlayer, type VizBasis, type VizCause, type VizPlace, type VizQuickControl } from "./player";
import type { PresetRef, VizDeviceSettings, VizPreset, VizPresetDetail, VizQuality, VizSettings } from "./types";

// --- what the page tells the session ----------------------------------------------------------------------------------

export interface SessionInputs {
  userId: string | null;
  deviceId: string | null;
  /** False: the Visualizer is off for the server or the person. */
  on: boolean;
  settings: VizSettings | null;
  device: VizDeviceSettings;
  capabilities: VizCapabilitiesAnswer | null;
  /** What the player shows: this device's song, or the one of the device that holds playback. */
  track: Track | null;
  /** The device that plays, when it isn't this one. */
  remote: { id: string; name: string } | null;
  context: PlaybackContext | null;
  next: { title: string; artist: string } | null;
  lyrics: Lyrics | null;
  lyricsPrefs: Pick<LyricsPrefs, "word_highlight" | "estimate_words">;
  /** The person's presets in the order of the gallery: what "next" and "previous" go through. */
  presets: readonly VizPreset[];
  /** The system or Sonara's theme asks for less movement. */
  reducedMotion: boolean;
  /** Changes when the look changes: fonts and theme colors are read again. */
  themeKey: string;
}

const EMPTY: SessionInputs = {
  userId: null,
  deviceId: null,
  on: true,
  settings: null,
  device: cachedDevice(),
  capabilities: null,
  track: null,
  remote: null,
  context: null,
  next: null,
  lyrics: null,
  lyricsPrefs: { word_highlight: true, estimate_words: false },
  presets: [],
  reducedMotion: false,
  themeKey: "",
};

export interface ChooseOptions {
  cause?: VizCause;
  /** The person chose exactly this one: with reduced motion it moves slowly instead of standing still. */
  deliberate?: boolean;
  /** The person said yes to strong flashing just now. */
  consented?: boolean;
  transition?: TransitionSpec;
}

export type ChooseResult = "done" | "not_found" | "needs_consent" | "refused" | "failed" | "off";

/** A place the picture can be in. The newest one that is there gets it. */
interface Surface {
  element: HTMLElement;
  place: VizPlace | "preview" | "test";
  insets: Insets;
}

/** What a workflow changed for as long as the picture is open; never saved. */
interface Steering {
  palette: { source: VizSettings["palette"]["source"]; colors?: string[]; behavior: "fixed" | "rotate" | "beat" } | null;
  look: { intensity?: number; brightness?: number; speed?: number } | null;
  quality: Exclude<ProfileId, "off" | "custom"> | null;
}

interface LoadedPreset {
  ref: PresetRef;
  doc: PresetDocument;
  name: string;
  author: string;
  category: string;
  flashing: "none" | "mild" | "strong";
  motion: "still" | "low" | "medium" | "high";
  controls: Record<string, ParamValue>;
  version: number;
}

const NO_INSETS: Insets = { top: 0, right: 0, bottom: 0, left: 0 };
/** A control's value is kept this long after the last move. */
const CONTROLS_SAVE_MS = 800;
const LAST_KEY = "sonara.visualizer.last";
const HELD_KEY = "sonara.visualizer.held";
const DOC_KEY = "sonara.visualizer.last-document";
/** The person's own documents kept for offline use only up to this size. */
const DOC_KEEP_BYTES = 200_000;
/** A picture that is closed lets go of its stage after this long, so moving between places doesn't start it again. */
const LINGER_MS = 1_500;
const TICK_MS = 1_000;
/** Before asking the server for a stored analysis, live analysis has this long to come. */
const LIVE_GRACE_MS = 1_500;

const quiet = <T>(work: () => T, otherwise: T): T => {
  try {
    return work();
  } catch {
    return otherwise;
  }
};

function storage(kind: "local" | "session"): Storage | null {
  return quiet(() => (kind === "local" ? localStorage : sessionStorage), null);
}

/** The engine's quality settings in the API's spelling, back. */
function qualityFrom(q: VizQuality): Partial<QualitySettings> {
  return {
    maxFps: q.max_fps,
    scale: q.scale,
    maxRatio: q.max_ratio,
    maxPixels: q.max_pixels,
    particles: q.particles,
    textureSize: q.texture_size,
    shaderSteps: q.shader_steps,
    effects: q.effects as QualitySettings["effects"],
    fftSize: q.fft_size,
    analysisRate: q.analysis_rate,
    antialias: q.antialias,
    detail3d: q.detail_3d,
    liveTransitions: q.live_transitions,
  };
}

const CAUSE_OF_PICK: Record<string, VizCause> = { rule: "rule", placed: "rotation", rotation: "rotation", theme: "theme" };

// --- the session ----------------------------------------------------------------------------------------------------

export class PlayerSession {
  private inputs: SessionInputs = EMPTY;
  private hub: AnalysisHub | null = null;
  private readonly stored: StoredSource = createStoredSource();
  private stage: Stage | null = null;
  private making: Promise<Stage | null> | null = null;
  readonly watchdog = new Watchdog();
  private readonly surfaces: Surface[] = [];
  private lingering: ReturnType<typeof setTimeout> | null = null;
  private ticking: ReturnType<typeof setInterval> | null = null;
  private readonly stops: (() => void)[] = [];

  private trackId: string | null = null;
  private held: Held | null = null;
  private picked: { trackId: string | null; answer: PickAnswer } | null = null;
  private rotation: Rotation | null = null;
  private rotationSince = 0;
  private steering: Steering = { palette: null, look: null, quality: null };
  private shown: LoadedPreset | null = null;
  private shownCause: VizCause = "fallback";
  private showing = 0;
  private readonly documents = new Map<PresetRef, LoadedPreset>();
  private readonly controlsToSave = new Map<PresetRef, { values: Record<string, ParamValue> | null; timer: ReturnType<typeof setTimeout> | null }>();

  private colors: { trackId: string; colors: CoverColors | null } | null = null;
  private artwork: { url: string; image: HTMLImageElement | null } | null = null;
  private analysisAsked = new Set<string>();
  private liveSince = 0;
  private analysisRetry: ReturnType<typeof setTimeout> | null = null;

  private openedAt = 0;
  private started = false;
  private usageSeconds = 0;
  private usageAt = 0;
  private lastBackend: string | null = null;
  private hubHasStored = false;
  private contextHooked: HTMLCanvasElement | null = null;
  private qualityKey = "";
  private strikesBefore = 0;
  private unhookContext: (() => void) | null = null;
  private fontsFor = "";
  private mode: VizPlace | null = null;
  private dimmed = false;

  constructor() {
    this.held = this.readHeld();
    this.stops.push(
      useVizPlayer.subscribe((s, prev) => {
        if (s.mode !== prev.mode) this.modeChanged(s.mode);
        // Ambient shows the song under its clock: the preset's own title steps back there.
        if (s.lyrics !== prev.lyrics || (s.mode !== prev.mode && (s.mode === "ambient" || prev.mode === "ambient"))) void this.redress();
      }),
      onVideoPicture((picture) => this.stage?.setMedia({ video: stageVideo(picture) })),
    );
    this.modeChanged(useVizPlayer.getState().mode);
  }

  // What the page calls ------------------------------------------------------------------------------------------------

  /** New facts from the page; only what changed is acted on. Never throws. */
  update(next: Partial<SessionInputs>): void {
    try {
      const before = this.inputs;
      const inputs = (this.inputs = { ...before, ...next });
      if (inputs.device !== before.device) keepDevice(inputs.device);
      if (!this.stage) return;
      if (inputs.device !== before.device || inputs.reducedMotion !== before.reducedMotion || inputs.settings?.safety !== before.settings?.safety) this.applyDevice();
      if (inputs.settings?.palette !== before.settings?.palette || inputs.themeKey !== before.themeKey) this.applyPalette();
      if (inputs.themeKey !== before.themeKey) void this.applyFonts();
      const trackId = inputs.track?.id ?? null;
      if (trackId !== this.trackId) this.trackChanged(trackId);
      else if (inputs.track !== before.track || inputs.next !== before.next) this.applyTrack();
      if (inputs.lyrics !== before.lyrics || inputs.lyricsPrefs !== before.lyricsPrefs) this.applyLyrics();
      if (inputs.settings && before.settings && wishesChanged(inputs.settings, before.settings)) void this.redress();
      if (inputs.on !== before.on && !inputs.on) this.publishStage();
    } catch {
      // A picture that can't take a change keeps what it had.
    }
  }

  /** The picture goes into `element` while it's there; the function lets it go again. */
  place(element: HTMLElement, place: Surface["place"], insets: Insets = NO_INSETS): () => void {
    const surface: Surface = { element, place, insets };
    this.surfaces.push(surface);
    if (this.lingering) clearTimeout(this.lingering);
    this.lingering = null;
    void this.ensure().then((stage) => {
      if (stage && this.surfaces.at(-1) === surface) this.attachTop();
    });
    return () => {
      const at = this.surfaces.indexOf(surface);
      if (at >= 0) this.surfaces.splice(at, 1);
      this.attachTop();
      if (!this.surfaces.length && this.mode === null) this.linger();
    };
  }

  /** Text, covers and lyrics keep out of what a place covers (its controls). */
  setInsets(element: HTMLElement, insets: Insets): void {
    const surface = this.surfaces.find((s) => s.element === element);
    if (!surface) return;
    surface.insets = insets;
    if (this.surfaces.at(-1) === surface) this.stage?.setMedia({ insets });
  }

  /** Shows a preset. A person's choice holds as they set it; everything else until the next song. */
  async choose(ref: PresetRef, options: ChooseOptions = {}): Promise<ChooseResult> {
    try {
      const cause = options.cause ?? "person";
      if (!this.inputs.on || this.inputs.device.profile === "off") return "off";
      const result = await this.show(ref, { ...options, cause });
      if (result === "done" && (cause === "person" || cause === "flow")) {
        this.held = { ref, cause, trackId: this.trackId, scope: this.inputs.settings?.keep_choice ?? "song" };
        if (cause === "person") this.rotation = null;
        this.keepHeld();
      }
      return result;
    } catch {
      return "failed";
    }
  }

  /** The next preset: the collection's next one while one takes turns, else the next in the person's list. */
  async next(cause: VizCause = "person", step = 1): Promise<ChooseResult> {
    if (this.rotation && !this.held) {
      const item = step > 0 ? this.rotation.advance() : this.rotation.back();
      this.rotationSince = performance.now();
      return item ? this.show(item.ref, { cause: cause === "person" ? "person" : "rotation", deliberate: cause === "person" }) : "not_found";
    }
    const list = this.inputs.presets.filter((p) => p.ref === this.shown?.ref || !refusal(p.ref, { flashing: p.flashing, category: p.category }, "rotation", this.allowed()));
    const refs = list.length ? list.map((p) => p.ref) : BUILTIN.map((b) => `builtin:${b.id}`);
    const at = this.shown ? refs.indexOf(this.shown.ref) : -1;
    const ref = refs[(((at < 0 && step < 0 ? 0 : at) + step) % refs.length + refs.length) % refs.length];
    return this.choose(ref, { cause, deliberate: cause === "person" });
  }

  /** Presets of a collection take turns (a workflow, or a person on the center's page). */
  async useCollection(id: string, cause: VizCause = "person"): Promise<ChooseResult> {
    try {
      const resolved = await playerApi.resolved(id, this.inputs.deviceId);
      return this.startRotation(resolved, cause);
    } catch (error) {
      return isApiError(error) && error.status === 404 ? "not_found" : "failed";
    }
  }

  /** "Try again" for a preset that was stopped, or that stopped too often on this device. */
  async retry(ref: PresetRef | null = this.shown?.ref ?? null): Promise<ChooseResult> {
    if (!ref) return "not_found";
    this.watchdog.forgive(ref);
    this.publishBlocked();
    this.documents.delete(ref);
    return this.choose(ref, { cause: "person", deliberate: true });
  }

  /** Lets a preset that stopped too often start by itself again, without showing it. */
  forgive(ref: PresetRef): void {
    this.watchdog.forgive(ref);
    this.publishBlocked();
  }

  /** Presets that stopped three times on this device (safe mode), the latest first. Also in `useVizPlayer().blocked`. */
  /**
   * Moves one of the preset's own controls (`useVizPlayer().quick`): the picture changes at once, other devices follow,
   * and it is kept as the person's value of that control (the preset's marks) a moment later.
   */
  setControl(id: string, value: ParamValue): boolean {
    const { stage, shown } = this;
    if (!stage || !shown || !useVizPlayer.getState().quick.some((c) => c.id === id)) return false;
    const changed = quiet(() => stage.setControl(id, value), false);
    shown.controls = { ...shown.controls, [id]: value };
    this.publishControls();
    this.saveControls(shown.ref, { [id]: value });
    return changed;
  }

  /** The preset's controls back as it was written. */
  async resetControls(): Promise<void> {
    const { stage, shown } = this;
    if (!stage || !shown || !Object.keys(shown.controls).length) return;
    shown.controls = {};
    try {
      await stage.update(this.dressed(shown));
    } catch {
      // The picture as it was; the music never hears of it.
    }
    this.publishControls();
    this.saveControls(shown.ref, null);
  }

  blockedPresets(): PresetRef[] {
    this.publishBlocked();
    return useVizPlayer.getState().blocked;
  }

  /** A workflow's command (docs/API.md "Commands to a device's Visualizer"). Decided at once, not when the picture is ready. */
  async obey(command: VizCommand): Promise<VizCommandResult> {
    const state = useVizPlayer.getState();
    if (command.action === "stop") {
      if (state.mode === null) return "done";
      const { closeViz } = await import("./player");
      closeViz({ all: true });
      return "done";
    }
    if (!this.inputs.on || this.inputs.device.profile === "off") return "off";
    if (command.action === "start") {
      const { openViz } = await import("./player");
      openViz(command.mode);
      if (command.preset) void this.choose(command.preset, { cause: "flow" });
      if (command.mode !== "immersive") return "done";
      // Immersive asks the browser for full screen as it opens; without a click the browser says no, and the picture
      // then shows "Full screen" for a click. That answer comes within a moment.
      for (let waited = 0; waited < 1_000; waited += 100) {
        if (useVizPlayer.getState().needsClick) return "needs_click";
        if (typeof document !== "undefined" && document.fullscreenElement) return "done";
        await new Promise((done) => setTimeout(done, 100));
      }
      return useVizPlayer.getState().needsClick ? "needs_click" : "done";
    }
    if (state.mode === null) return "not_open";
    switch (command.action) {
      case "preset": {
        const result = await withTimeout(this.choose(command.preset, { cause: "flow" }), 2_000, "done");
        return result === "done" ? "done" : result === "not_found" ? "not_found" : result === "off" ? "off" : "failed";
      }
      case "collection": {
        const result = await withTimeout(this.useCollection(command.collection, "flow"), 2_000, "done");
        return result === "done" ? "done" : result === "not_found" ? "not_found" : "failed";
      }
      case "next":
      case "previous": {
        void this.next("flow", command.action === "next" ? 1 : -1);
        return "done";
      }
      case "palette":
        this.steering.palette = { source: command.source, colors: command.colors, behavior: command.behavior };
        this.applyPalette();
        return "done";
      case "look":
        this.steering.look = { ...this.steering.look, ...command };
        this.applyDevice();
        return "done";
      case "quality":
        this.steering.quality = command.profile;
        this.applyDevice();
        return "done";
      default:
        return "failed";
    }
  }

  /** The picture's numbers now, for the settings and the info panel. */
  stats(): (Measured & { width: number; height: number; scale: number }) | null {
    const stage = this.stage;
    if (!stage) return null;
    const s = stage.stats();
    return { fps: s.fps, frameMs: s.frameMs, gpuMs: s.gpuMs, backend: s.backend, reduced: s.reduced, software: false, width: s.width, height: s.height, scale: s.scale };
  }

  /** The 10-second test: the picture at High, measured, then back to the device's settings. `element`: where it runs. */
  async test(element: HTMLElement, seconds = 10, onProgress?: (left: number) => void): Promise<{ measured: Measured; proposal: ReturnType<typeof proposeProfile> }> {
    const release = this.place(element, "test");
    const stage = await this.ensure();
    try {
      if (!stage) throw new Error("There is nothing to draw with in this browser.");
      if (!this.shown) await this.decide(true);
      stage.setAdaptive(false);
      stage.setQuality("high");
      this.qualityKey = "";
      const samples: { fps: number; frameMs: number; gpuMs: number | null }[] = [];
      for (let left = seconds; left > 0; left -= 1) {
        onProgress?.(left);
        await new Promise((done) => setTimeout(done, 1_000));
        // The first second is for starting.
        if (left < seconds) samples.push(stage.stats());
      }
      const s = stage.stats();
      const mean = (pick: (x: (typeof samples)[number]) => number) => samples.reduce((sum, x) => sum + pick(x), 0) / Math.max(1, samples.length);
      const gpu = samples.filter((x) => x.gpuMs !== null);
      const { capabilities } = await import("@/lib/visualizer/render/capabilities");
      const measured: Measured = {
        fps: mean((x) => x.fps),
        frameMs: mean((x) => x.frameMs),
        gpuMs: gpu.length ? gpu.reduce((sum, x) => sum + (x.gpuMs ?? 0), 0) / gpu.length : null,
        backend: s.backend,
        reduced: s.reduced,
        software: quiet(() => capabilities().software, false),
      };
      return { measured, proposal: proposeProfile(measured) };
    } finally {
      release();
      this.applyDevice();
    }
  }

  /** The accessible name of the picture. */
  label(): string {
    const name = this.shown?.name ?? "Visualizer";
    const track = this.inputs.track;
    return track ? `${name}: a moving picture to ${track.title} by ${track.artists.map((a) => a.name).join(", ")}` : `${name}: a moving picture`;
  }

  /** Ambient mode dims after a while without anybody. */
  setDimmed(dimmed: boolean): void {
    if (dimmed === this.dimmed) return;
    this.dimmed = dimmed;
    this.applyDevice();
  }

  dispose(): void {
    this.close();
    for (const stop of this.stops.splice(0)) quiet(stop, undefined);
  }

  // Lifecycle ----------------------------------------------------------------------------------------------------------

  private modeChanged(mode: VizPlace | null): void {
    const before = this.mode;
    this.mode = mode;
    quiet(() => liveMode(mode ?? "off"), undefined);
    if (mode === null) {
      if (before !== null) this.ended();
      if (!this.surfaces.length) this.linger();
      return;
    }
    if (this.lingering) clearTimeout(this.lingering);
    this.lingering = null;
    if (before === null) {
      this.openedAt = performance.now();
      this.started = false;
    }
    if (this.stage) this.applyDevice();
    void this.ensure().then(() => {
      if (!this.shown) void this.decide(true);
    });
  }

  private linger(): void {
    if (this.lingering) clearTimeout(this.lingering);
    this.lingering = setTimeout(() => {
      this.lingering = null;
      if (!this.surfaces.length && this.mode === null) this.close();
    }, LINGER_MS);
  }

  /** Makes the stage the first time somebody needs it. */
  private ensure(): Promise<Stage | null> {
    if (this.stage) return Promise.resolve(this.stage);
    this.making ??= (async () => {
      try {
        useVizPlayer.setState({ loading: true });
        if (!this.hub) {
          const hub = await pageHub();
          hub.addSource(this.stored);
          this.stops.push(hub.onStatus(() => this.publishBasis()));
          this.hub = hub;
        }
        const hub = this.hub;
        const stage = createStage(null, {
          hub,
          media: { ...NO_MEDIA, image: (id) => this.image(id) },
          env: { watchdog: this.watchdog },
          onStatus: (status) => this.stageStatus(status),
        });
        this.stage = stage;
        this.qualityKey = "";
        sharePageHub(hub);
        this.trackId = null;
        this.applyDevice();
        this.applyPalette();
        void this.applyFonts();
        this.trackChanged(this.inputs.track?.id ?? null);
        this.applyLyrics();
        this.stage.setMedia({ video: stageVideo(videoPicture()) });
        this.attachTop();
        this.ticking ??= setInterval(() => this.tick(), TICK_MS);
        this.publishBlocked();
        useVizPlayer.setState({ loading: false, failed: null });
        return stage;
      } catch {
        useVizPlayer.setState({ loading: false, failed: "The visualizer couldn’t be loaded. The music isn’t affected." });
        return null;
      } finally {
        this.making = null;
      }
    })();
    return this.making;
  }

  private attachTop(): void {
    const top = this.surfaces.at(-1) ?? null;
    quiet(() => {
      this.stage?.attach(top?.element ?? null);
      this.stage?.setMedia({ insets: top?.insets ?? NO_INSETS });
      this.hookContext();
    }, undefined);
  }

  /** Lets go of everything: the stage, timers, the shared hub. The hub itself stays for the page. */
  private close(): void {
    if (this.ticking) clearInterval(this.ticking);
    this.ticking = null;
    if (this.analysisRetry) clearTimeout(this.analysisRetry);
    this.analysisRetry = null;
    this.unhookContext?.();
    this.unhookContext = null;
    quiet(() => this.stage?.dispose(), undefined);
    this.stage = null;
    this.shown = null;
    this.rotation = null;
    this.picked = null;
    this.trackId = null;
    this.steering = { palette: null, look: null, quality: null };
    quiet(() => sharePageHub(null), undefined);
    if (this.held?.cause === "flow") this.held = null;
    resetVizStatus();
  }

  private ended(): void {
    this.flushUsage();
    if (this.started) liveReport({ event: "ended", preset_ref: this.shown?.ref ?? null, seconds: Math.round((performance.now() - this.openedAt) / 1000) });
    this.started = false;
  }

  private tick(): void {
    quiet(() => {
      this.publishBasis();
      this.publishPerformance();
      this.lookForAnalysis();
      this.turn(false);
      const now = performance.now();
      if (this.shown && this.hub?.playing && this.mode !== null) this.usageSeconds += (now - (this.usageAt || now)) / 1000;
      this.usageAt = now;
      if (this.usageSeconds >= 60) this.flushUsage();
    }, undefined);
  }

  /** How the picture runs, for whoever follows this device (`performance` on `/ws/visualizer`; the link sends changes only). */
  private publishPerformance(): void {
    const s = this.mode !== null ? this.stats() : null;
    if (!s?.backend) return;
    const profile = this.qualityKey ? this.qualityKey.split("|")[0] : null;
    livePerformance({ fps: Math.round(s.fps), frame_ms: Math.round(s.frameMs * 10) / 10, backend: s.backend, profile, scale: Math.round(s.scale * 100) / 100, reduced: s.reduced });
  }

  // Choosing ------------------------------------------------------------------------------------------------------------

  /** What shows when nobody chose: a choice that still holds, the server's pick, or this device's order. */
  private async decide(first: boolean): Promise<void> {
    if (!this.stage || (this.mode === null && this.surfaces.length === 0)) return;
    if (holds(this.held, this.trackId)) {
      if (first || this.shown?.ref !== this.held!.ref) await this.show(this.held!.ref, { cause: this.held!.cause, deliberate: this.held!.cause === "person" });
      return;
    }
    this.held = null;
    this.keepHeld();
    if (this.rotation && !first) {
      this.turn(true);
      return;
    }
    const answer = await this.pick();
    if (answer?.collection) {
      try {
        const resolved = await playerApi.resolved(answer.collection.id, this.inputs.deviceId);
        if ((await this.startRotation(resolved, "rotation")) === "done") return;
      } catch {
        // Then the device's own order.
      }
    } else if (answer?.preset && (await this.show(answer.preset.ref, { cause: CAUSE_OF_PICK[answer.by] ?? "fallback", transition: transitionOf(answer.transition) })) === "done") return;
    for (const ref of this.fallbacks()) if ((await this.show(ref, { cause: "fallback" })) === "done") return;
  }

  private fallbacks(): PresetRef[] {
    const { device, settings, capabilities } = this.inputs;
    return fallbackRefs({
      device: device.default_preset,
      start: settings?.start_preset,
      theme: capabilities?.theme?.preset,
      last: quiet(() => storage("local")?.getItem(LAST_KEY) ?? null, null),
      server: capabilities?.default_preset,
    });
  }

  /** Asks the server once per song; null without an answer. Playback never waits for it. */
  private async pick(): Promise<PickAnswer | null> {
    const trackId = this.trackId;
    if (this.picked && this.picked.trackId === trackId) return this.picked.answer;
    const { context, deviceId } = this.inputs;
    const screen: ("small" | "tv" | "vertical")[] = [];
    if (typeof window !== "undefined") {
      if (window.innerWidth < 640) screen.push("small");
      if (window.innerWidth >= 1920) screen.push("tv");
      if (window.innerHeight > window.innerWidth) screen.push("vertical");
    }
    try {
      const answer = await withTimeout(
        playerApi.pick({
          track_id: trackId,
          context: context?.id ? { type: context.type, id: context.id } : null,
          device_id: deviceId,
          screen,
          timezone: quiet(() => Intl.DateTimeFormat().resolvedOptions().timeZone, undefined),
        }),
        4_000,
        null,
      );
      if (!answer) return null;
      this.picked = { trackId, answer };
      useVizPlayer.setState({ why: answer.reason || null });
      this.applyDevice();
      this.applyPalette();
      return answer;
    } catch {
      return null;
    }
  }

  private async startRotation(resolved: ResolvedCollection, cause: VizCause): Promise<ChooseResult> {
    const allowed = this.allowed();
    const caps = await import("@/lib/visualizer/render/capabilities").then((m) => quiet(() => m.capabilities(), null));
    const rotation = new Rotation(resolved, (item) => {
      const backends = item.requirements.backends ?? [];
      const drawable = !backends.length || backends.includes("lite") || (caps?.webgl2 ? true : !backends.every((b) => b === "webgl2"));
      return drawable && !refusal(item.ref, { flashing: item.flashing, category: item.category }, "rotation", allowed);
    });
    if (rotation.empty) {
      useVizPlayer.setState({ notice: `None of the presets in ${resolved.name} can be shown on this device.` });
      return "refused";
    }
    this.rotation = rotation;
    if (cause === "person" || cause === "flow") this.held = null;
    const first = rotation.advance()!;
    this.rotationSince = performance.now();
    useVizPlayer.setState({ why: `Presets take turns from the collection ${resolved.name}.` });
    return this.show(first.ref, { cause: cause === "person" ? "person" : cause === "flow" ? "flow" : "rotation", transition: transitionOf(resolved.transition) });
  }

  /** The collection's next one when it's time (every second, and at a new song). */
  private turn(trackChanged: boolean): void {
    const rotation = this.rotation;
    if (!rotation || this.held || !this.shown) return;
    const elapsed = (performance.now() - this.rotationSince) / 1000;
    if (!rotation.due({ trackChanged, elapsed, beats: null, quietBegan: null })) return;
    const item = rotation.advance();
    this.rotationSince = performance.now();
    if (item && item.ref !== this.shown.ref) void this.show(item.ref, { cause: "rotation", transition: transitionOf(rotation.collection.transition) });
  }

  private allowed() {
    return {
      problematic: (ref: PresetRef) => this.watchdog.problematic(ref),
      strongAllowed: this.inputs.device.strong_allowed,
      disabledCategories: this.inputs.settings?.disabled_categories ?? [],
    };
  }

  /** Loads a preset, checks it may start like this, dresses it with the person's wishes and puts it on the stage. */
  private async show(ref: PresetRef, options: ChooseOptions & { cause: VizCause }): Promise<ChooseResult> {
    const stage = await this.ensure();
    if (!stage) return "failed";
    const mine = (this.showing += 1);
    const loaded = await this.load(ref);
    if (mine !== this.showing) return "done";
    if (!loaded) {
      if (options.cause === "person") useVizPlayer.setState({ notice: "That preset isn’t there any more, or nobody shares it with you." });
      return "not_found";
    }
    const why = refusal(ref, loaded, options.cause, this.allowed());
    if (why === "strong" && options.cause === "person" && !options.consented) {
      useVizPlayer.setState({ consent: { ref, name: loaded.name } });
      return "needs_consent";
    }
    if (why && !(why === "strong" && options.consented)) {
      useVizPlayer.setState({ notice: refusalText(loaded.name, why) });
      return "refused";
    }
    const previous = this.shown;
    const strikes = this.watchdog.strikes(ref);
    const result = await stage.show(this.dressed(loaded), { ref, deliberate: options.deliberate ?? options.cause === "person", transition: options.transition });
    if (result.superseded || mine !== this.showing) return "done";
    if (!result.shown) {
      this.report({ event: "error", preset_ref: ref, code: (result.error?.code ?? "failed").replace(/[^a-z0-9_]/g, "_").slice(0, 40) });
      if (options.cause === "person") useVizPlayer.setState({ notice: result.error?.message ?? "The preset couldn’t be shown." });
      return "failed";
    }
    this.strikesBefore = strikes;
    this.flushUsage();
    this.shown = loaded;
    this.shownCause = options.cause;
    useVizPlayer.setState({
      shown: { ref, name: loaded.name, author: loaded.author, category: loaded.category, flashing: loaded.flashing, motion: loaded.motion, cause: options.cause },
      notice: null,
      consent: null,
      wantsLyrics: this.wantsLyrics(),
      ...(options.cause === "person" ? { why: "You chose it." } : options.cause === "flow" ? { why: "A workflow chose it." } : {}),
    });
    quiet(() => livePreset(ref, liveControls(loaded.controls)), undefined);
    this.applyPalette();
    this.remember(loaded);
    void playerApi.used(ref, { starts: 1, seconds: 0 }).catch(() => undefined);
    const backend = stage.status.backend ?? undefined;
    if (!this.started && this.mode !== null) {
      this.started = true;
      this.report({ event: "started", preset_ref: ref, mode: this.mode, backend, cause: options.cause });
    } else if (previous && previous.ref !== ref) this.report({ event: "preset", preset_ref: ref, previous_preset_ref: previous.ref, cause: options.cause, backend });
    if (result.problems.length) useVizPlayer.setState({ notice: result.problems[0].message });
    this.publishControls();
    return "done";
  }

  private dressed(loaded: LoadedPreset): PresetDocument {
    const settings = this.inputs.settings;
    const lyricsOverride = useVizPlayer.getState().lyrics;
    const doc = Object.keys(loaded.controls).length ? applyControls(loaded.doc, loaded.controls, CATALOG) : loaded.doc;
    if (!settings) return lyricsOverride === false ? withoutLyrics(doc) : doc;
    const wishes = wishesOf(settings);
    if (lyricsOverride !== null && wishes.lyrics) wishes.lyrics = { ...wishes.lyrics, on: lyricsOverride };
    if (this.mode === "ambient") wishes.trackInfo = "off";
    const dressed = dress(doc, wishes);
    // "Lyrics off" for this picture also hides a preset's own lyrics.
    return lyricsOverride === false ? withoutLyrics(dressed) : dressed;
  }

  /** The preset again with changed wishes (lyrics, track info, still covers): what didn't change keeps running. */
  private async redress(): Promise<void> {
    const { stage, shown } = this;
    if (!stage || !shown) return;
    await stage.update(this.dressed(shown));
    useVizPlayer.setState({ wantsLyrics: this.wantsLyrics() });
    this.publishControls();
  }

  private wantsLyrics(): boolean {
    const doc = this.shown ? this.dressed(this.shown) : null;
    return Boolean(doc?.scene.layers.some((l) => l.type === "lyrics" && l.visible));
  }

  private async load(ref: PresetRef): Promise<LoadedPreset | null> {
    const known = this.documents.get(ref);
    if (known) return known;
    let loaded: LoadedPreset | null = null;
    if (ref.startsWith("builtin:")) {
      const doc = await loadBuiltin(ref.slice(8)).catch(() => null);
      const marks = this.inputs.presets.find((p) => p.ref === ref)?.marks;
      if (doc) loaded = fromDocument(ref, doc, (marks?.controls ?? {}) as Record<string, ParamValue>, 0);
    } else {
      try {
        const detail: VizPresetDetail = await vizApi.preset(ref);
        loaded = { ...fromDocument(ref, detail.document as PresetDocument, detail.marks.controls as Record<string, ParamValue>, detail.version), name: detail.name, author: detail.author, category: detail.category, flashing: detail.flashing, motion: detail.motion };
      } catch (error) {
        // Offline: the last one used, as it was kept.
        if (isApiError(error) && error.status === 404) return null;
        loaded = this.keptDocument(ref);
      }
    }
    if (loaded) this.documents.set(ref, loaded);
    return loaded;
  }

  private remember(loaded: LoadedPreset): void {
    const local = storage("local");
    quiet(() => {
      local?.setItem(LAST_KEY, loaded.ref);
      if (loaded.ref.startsWith("preset:")) {
        const text = JSON.stringify({ ref: loaded.ref, doc: loaded.doc, name: loaded.name, category: loaded.category, flashing: loaded.flashing, motion: loaded.motion });
        if (text.length <= DOC_KEEP_BYTES) local?.setItem(DOC_KEY, text);
      }
    }, undefined);
  }

  private keptDocument(ref: PresetRef): LoadedPreset | null {
    return quiet(() => {
      const kept = JSON.parse(storage("local")?.getItem(DOC_KEY) ?? "null") as { ref: string; doc: PresetDocument; name: string; category: string; flashing: LoadedPreset["flashing"]; motion: LoadedPreset["motion"] } | null;
      if (!kept || kept.ref !== ref) return null;
      return { ...fromDocument(ref, kept.doc, {}, 0), name: kept.name, category: kept.category, flashing: kept.flashing, motion: kept.motion };
    }, null);
  }

  private readHeld(): Held | null {
    return quiet(() => {
      const raw = JSON.parse(storage("local")?.getItem(HELD_KEY) ?? storage("session")?.getItem(HELD_KEY) ?? "null") as Held | null;
      return raw && typeof raw.ref === "string" && raw.cause === "person" && (raw.scope === "always" || raw.scope === "session") ? raw : null;
    }, null);
  }

  /** "Always" is kept on this device, "this session" for the tab. */
  private keepHeld(): void {
    quiet(() => {
      const held = this.held?.cause === "person" ? this.held : null;
      storage("local")?.removeItem(HELD_KEY);
      storage("session")?.removeItem(HELD_KEY);
      if (held?.scope === "always") storage("local")?.setItem(HELD_KEY, JSON.stringify(held));
      if (held?.scope === "session") storage("session")?.setItem(HELD_KEY, JSON.stringify(held));
    }, undefined);
  }

  // What plays ----------------------------------------------------------------------------------------------------------

  private trackChanged(trackId: string | null): void {
    const first = this.trackId === null && !this.shown;
    this.trackId = trackId;
    this.liveSince = performance.now();
    this.applyTrack();
    this.applyLyrics();
    if (trackId) void this.loadColors(trackId);
    if (!first || this.shown) {
      if (this.rotation && !holds(this.held, trackId)) {
        this.held = null;
        this.turn(true);
      } else if (!holds(this.held, trackId)) void this.decide(false);
    }
  }

  private applyTrack(): void {
    const stage = this.stage;
    const track = this.inputs.track;
    if (!stage) return;
    const media: Partial<StageMedia> = {
      track: track
        ? { id: track.id, title: track.title, artist: track.artists.map((a) => a.name).join(", "), album: track.album?.title ?? null, durationS: track.duration_ms / 1000 }
        : null,
      next: this.inputs.next,
      artworkUrl: track?.artwork_url ?? null,
    };
    const url = track?.artwork_url ?? null;
    if (!url) {
      this.artwork = null;
      stage.setMedia({ ...media, artwork: null });
      this.applyPalette();
      return;
    }
    if (this.artwork?.url === url) {
      stage.setMedia(media);
      return;
    }
    // The old cover stays until the new one is decoded; then track, cover and colors change in one turn.
    const image = new Image();
    image.decoding = "async";
    image.src = url;
    const wanted = url;
    void image
      .decode()
      .then(
        () => image,
        () => null,
      )
      .then((decoded) => {
        if (this.inputs.track?.artwork_url !== wanted || !this.stage) return;
        this.artwork = { url: wanted, image: decoded };
        this.stage.setMedia({ ...media, artwork: decoded });
        this.applyPalette();
      });
  }

  private applyLyrics(): void {
    const { lyrics, track, lyricsPrefs } = this.inputs;
    const ours = lyrics && track && lyrics.track_id === track.id ? lyrics : null;
    this.stage?.setMedia({ lyrics: quiet(() => stageLyrics(ours, lyricsPrefs), null) });
  }

  private async loadColors(trackId: string): Promise<void> {
    if (this.colors?.trackId === trackId) return;
    try {
      const { items } = await playerApi.palettes([trackId]);
      this.colors = { trackId, colors: items[0] ?? null };
    } catch {
      this.colors = { trackId, colors: null };
    }
    if (this.trackId === trackId) this.applyPalette();
  }

  private applyPalette(): void {
    const stage = this.stage;
    if (!stage) return;
    quiet(() => {
      const { settings, track } = this.inputs;
      const doc = stage.document;
      const pick = this.picked?.trackId === this.trackId ? this.picked.answer : null;
      const steering = this.steering.palette;
      const base = settings?.palette ?? null;
      // A workflow's colors hold while it's open, but never over colors the person locked.
      const wanted = steering && !base?.locked ? { ...(base ?? { colors: [], locked: false, look: "normal" as const }), ...steering, colors: steering.colors ?? [] } : base;
      const rule = !base?.locked && pick?.palette ? (pick.palette.source as VizSettings["palette"]["source"]) : null;
      const colors = this.colors?.trackId === this.trackId ? this.colors.colors : null;
      const inputs = paletteInputs({
        track: track ? { id: track.id } : null,
        colors,
        pixels: colors || !this.artwork?.image ? null : coverColors(this.artwork.image),
        theme: quiet(() => themeColors(), null),
      });
      const spec: PaletteSpec | null = doc ? personPalette(wanted, doc.scene.palette, { rule }) : null;
      const custom = rule === "custom" && pick?.palette?.colors.length ? { ...spec!, source: "custom" as const, colors: pick.palette.colors } : spec;
      stage.setPalette(custom, inputs);
      const shown = doc ? resolvePalette(custom ?? doc.scene.palette, inputs) : null;
      if (shown) livePalette(shown.colors, (custom ?? doc!.scene.palette).source);
    }, undefined);
  }

  private async applyFonts(): Promise<void> {
    const key = this.inputs.themeKey;
    if (this.fontsFor === key && this.fontsFor !== "") return;
    this.fontsFor = key;
    const fonts = await stageFonts().catch(() => null);
    if (fonts && this.fontsFor === key) this.stage?.setMedia({ fonts });
  }

  /** The device's profile, backend and offset, the person's safety, what a rule or a workflow changed, ambient's calm. */
  private applyDevice(): void {
    const stage = this.stage;
    if (!stage) return;
    quiet(() => {
      const { device, settings, reducedMotion } = this.inputs;
      const pick = this.picked?.trackId === this.trackId ? this.picked.answer : null;
      const own = cleanSafety(settings?.safety ?? null);
      const look = this.steering.look;
      const ambient = this.mode === "ambient";
      const safety: SafetySettings = {
        ...own,
        // "full" turns the flash limiter off: only where somebody accepted the warning on this device. A device that asks
        // for reduced motion gets reduced flashing too (large areas only change slowly).
        flashing: reducedMotion ? "reduced" : own.flashing === "full" && !device.strong_allowed ? "standard" : own.flashing,
        motion: reducedMotion ? "reduced" : own.motion,
        // A rule or a workflow can make it calmer, never stronger than the person allows.
        intensity: Math.min(own.intensity, pick?.intensity ?? 1, look?.intensity ?? 1),
        brightness: Math.max(0.1, Math.min(own.brightness, pick?.brightness ?? 1, look?.brightness ?? 1) * (ambient && this.dimmed ? device.ambient.dim : 1)),
        speed: Math.max(0.1, Math.min(2, (look?.speed ?? own.speed) * (ambient ? 0.5 : 1))),
      };
      stage.setSafety(safety);
      const chosen: ProfileId = this.steering.quality ?? (device.profile === "off" ? "battery" : device.profile);
      // Ambient runs for hours: never above Low.
      const profile: ProfileId = ambient && !["battery", "minimal", "low", "custom"].includes(chosen) ? "low" : chosen;
      const key = `${profile}|${device.adaptive}|${JSON.stringify(device.quality)}`;
      if (key !== this.qualityKey) {
        this.qualityKey = key;
        if (profile === "custom" && device.quality) stage.setQuality("custom", qualityFrom(device.quality));
        else stage.setQuality(profile === "custom" ? "balanced" : profile);
        stage.setAdaptive(device.adaptive);
      }
      void stage.setBackend(device.backend === "automatic" ? "auto" : device.backend);
      this.hub?.setOffset(device.sync_offset_ms);
      if (device.profile === "off") this.stage?.pause();
      else this.stage?.resume();
    }, undefined);
  }

  // Stored analysis -----------------------------------------------------------------------------------------------------

  /** Asks the server for the song's analysis once this browser can't hear it itself (another device, a video, iPhone). */
  private lookForAnalysis(): void {
    const hub = this.hub;
    const trackId = this.trackId;
    if (!hub || !trackId || !this.inputs.capabilities?.stored_analysis || this.analysisAsked.has(trackId)) return;
    const status = hub.status();
    const live = status.source === "live" && !status.silent;
    if (live || !hub.playing) {
      if (live) this.liveSince = performance.now();
      return;
    }
    if (performance.now() - this.liveSince < LIVE_GRACE_MS) return;
    this.analysisAsked.add(trackId);
    void this.fetchAnalysis(trackId);
  }

  private async fetchAnalysis(trackId: string, attempt = 0): Promise<void> {
    try {
      const answer = await playerApi.analysis(trackId);
      if (this.trackId !== trackId) {
        this.analysisAsked.delete(trackId);
        return;
      }
      if (isAnalysis(answer)) {
        this.stored.setAnalysis(trackId, parseStored(answer));
        this.publishBasis();
        return;
      }
      if (isPending(answer) && answer.state === "preparing" && attempt < 20) {
        this.analysisRetry = setTimeout(() => void this.fetchAnalysis(trackId, attempt + 1), Math.max(1_000, answer.retry_after_ms));
        return;
      }
      this.stored.setAnalysis(trackId, null, "The server can’t reach this song’s file right now.");
    } catch (error) {
      // 409/503: nothing to analyse here, or the server can't now; asking again won't change it this session.
      if (!isApiError(error)) this.analysisAsked.delete(trackId);
    }
  }

  // Status ------------------------------------------------------------------------------------------------------------

  private stageStatus(status: StageStatus): void {
    quiet(() => {
      const before = useVizPlayer.getState().stage;
      useVizPlayer.setState({ stage: { state: status.state, backend: status.backend, reason: status.reason } });
      const order = ["webgl2", "canvas2d", "lite"];
      if (status.backend && this.lastBackend && order.indexOf(status.backend) > order.indexOf(this.lastBackend as string))
        this.report({ event: "fallback", preset_ref: status.ref, backend: status.backend });
      if (status.backend) this.lastBackend = status.backend;
      // A simpler scene (or the lightweight picture) has fewer controls that do something.
      this.publishControls();
      if (status.state === "stopped" && before?.state !== "stopped") {
        const ref = status.ref;
        const slow = ref !== null && this.watchdog.strikes(ref) > this.strikesBefore;
        this.report(slow ? { event: "slow", preset_ref: ref, backend: status.backend ?? undefined } : { event: "error", preset_ref: ref, code: "stopped", backend: status.backend ?? undefined });
        this.publishBlocked();
      }
      this.hookContext();
    }, undefined);
  }

  /** The graphics driver took its context back: the stage starts again by itself; the server counts it. */
  private hookContext(): void {
    const element = this.stage?.element;
    if (!(element instanceof HTMLCanvasElement) || this.contextHooked === element) return;
    this.unhookContext?.();
    const lost = () => this.report({ event: "context_lost", preset_ref: this.shown?.ref ?? null, backend: "webgl2" });
    element.addEventListener("webglcontextlost", lost);
    this.contextHooked = element;
    this.unhookContext = () => {
      element.removeEventListener("webglcontextlost", lost);
      this.contextHooked = null;
    };
  }

  private publishBasis(): void {
    const hub = this.hub;
    if (!hub || !this.stage) return;
    const status = hub.status();
    const remote = this.inputs.remote;
    const embed = videoPicture()?.kind === "embed";
    const support = analysisSupport();
    const why: VizBasis["why"] =
      status.source === "live" ? (status.silent ? "silent" : null)
      : remote ? "device"
      : embed ? "embed"
      : support.state === "pending" ? "not_started"
      : support.reason === NO_SOUND_PROCESSING ? "ios"
      : support.reason === NO_WEB_AUDIO ? "no_web_audio"
      : support.state === "unavailable" ? "failed"
      : null;
    const basis: VizBasis = {
      kind: status.source === "live" ? "live" : status.source === "remote" ? "remote" : status.source === "stored" ? "stored" : "none",
      why,
      reason: status.reason,
      playing: hub.playing,
      silent: status.silent,
      delayMs: status.delayMs,
      delayClamped: status.delayClamped,
      beats: status.beatBasis === "none" ? "none" : "estimated",
      device: remote?.name ?? null,
    };
    const old = useVizPlayer.getState().basis;
    if (!old || JSON.stringify(old) !== JSON.stringify(basis)) useVizPlayer.setState({ basis });
  }

  private publishStage(): void {
    const stage = this.stage;
    if (stage) useVizPlayer.setState({ stage: { state: stage.status.state, backend: stage.status.backend, reason: stage.status.reason } });
  }

  /** The preset's controls that move something in the picture as drawn now, for the player's quick controls. */
  private publishControls(): void {
    const { stage, shown } = this;
    const quick = quiet((): VizQuickControl[] => {
      const doc = stage?.document;
      if (!stage || !shown || !doc) return [];
      const live = new Set(stage.controls);
      const out: VizQuickControl[] = [];
      for (const control of doc.controls) {
        if (!live.has(control.id) || (control.type !== "number" && control.type !== "boolean" && control.type !== "choice" && control.type !== "color")) continue;
        const value = controlValue(doc.scene, control, CATALOG) ?? control.default;
        const spec = control.targets[0] ? targetIn(doc.scene, control.targets[0].path, CATALOG)?.spec : undefined;
        const choices = spec?.type === "choice" ? spec.choices.map((c) => ({ value: c.value, label: c.label })) : [];
        if (control.type === "choice" && !choices.length) continue;
        if (typeof value !== "number" && typeof value !== "boolean" && typeof value !== "string") continue;
        const initial = control.default;
        out.push({ id: control.id, label: control.label, help: control.help ?? null, type: control.type, value, initial: typeof initial === "number" || typeof initial === "boolean" || typeof initial === "string" ? initial : value, choices });
      }
      return out;
    }, []);
    const before = useVizPlayer.getState().quick;
    if (JSON.stringify(before) !== JSON.stringify(quick)) useVizPlayer.setState({ quick });
  }

  /** Keeps the person's values of a preset's controls on the server and tells other devices, a moment after the last move. */
  private saveControls(ref: PresetRef, values: Record<string, ParamValue> | null): void {
    const pending = this.controlsToSave.get(ref) ?? { values: {}, timer: null };
    if (pending.timer) clearTimeout(pending.timer);
    pending.values = values === null ? null : { ...(pending.values ?? {}), ...values };
    pending.timer = setTimeout(() => {
      this.controlsToSave.delete(ref);
      if (this.shown?.ref === ref) quiet(() => livePreset(ref, liveControls(this.shown!.controls)), undefined);
      void vizApi.mark(ref, { controls: pending.values }).catch(() => undefined);
    }, CONTROLS_SAVE_MS);
    this.controlsToSave.set(ref, pending);
  }

  private publishBlocked(): void {
    useVizPlayer.setState({ blocked: quiet(() => this.watchdog.list(), []) });
  }

  private report(report: Report): void {
    quiet(() => liveReport(report), undefined);
  }

  private flushUsage(): void {
    const seconds = Math.round(this.usageSeconds);
    const ref = this.shown?.ref;
    this.usageSeconds = 0;
    if (ref && seconds > 0) void playerApi.used(ref, { starts: 0, seconds }).catch(() => undefined);
  }

  /** `asset:<uuid>` of a preset, decoded. */
  private async image(id: string): Promise<ImageBitmap | null> {
    const uuid = /^asset:([0-9a-f-]{36})$/.exec(id)?.[1];
    if (!uuid || typeof createImageBitmap !== "function") return null;
    try {
      const response = await fetch(`/api/v1/visualizer/images/${uuid}`, { credentials: "same-origin" });
      return response.ok ? await createImageBitmap(await response.blob()) : null;
    } catch {
      return null;
    }
  }
}

// --- helpers ----------------------------------------------------------------------------------------------------------

function fromDocument(ref: PresetRef, doc: PresetDocument, controls: Record<string, ParamValue>, version: number): LoadedPreset {
  return {
    ref,
    doc,
    name: doc.meta.name,
    author: doc.meta.author,
    category: doc.meta.category,
    flashing: doc.accessibility.flashing,
    motion: doc.accessibility.motion,
    controls,
    version,
  };
}

function withoutLyrics(doc: PresetDocument): PresetDocument {
  const hide = (scene: PresetDocument["scene"]) =>
    scene.layers.some((l) => l.type === "lyrics" && l.visible) ? { ...scene, layers: scene.layers.map((l) => (l.type === "lyrics" ? { ...l, visible: false } : l)) } : scene;
  const scene = hide(doc.scene);
  const fallback = doc.fallback ? hide(doc.fallback) : undefined;
  return scene === doc.scene && fallback === doc.fallback ? doc : { ...doc, scene, ...(fallback ? { fallback } : {}) };
}

function liveControls(controls: Record<string, ParamValue>): Record<string, number | boolean | string> {
  const out: Record<string, number | boolean | string> = {};
  for (const [key, value] of Object.entries(controls)) if (typeof value === "number" || typeof value === "boolean" || typeof value === "string") out[key] = value;
  return out;
}

function transitionOf(t: { type: string; duration: number } | null | undefined): TransitionSpec | undefined {
  return t ? ({ type: t.type, duration: t.duration } as TransitionSpec) : undefined;
}

function wishesChanged(a: VizSettings, b: VizSettings): boolean {
  return a.track_info !== b.track_info || a.artwork_motion !== b.artwork_motion || JSON.stringify(a.lyrics) !== JSON.stringify(b.lyrics);
}

function withTimeout<T, F>(work: Promise<T>, ms: number, otherwise: F): Promise<T | F> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(otherwise), ms);
    work.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      () => {
        clearTimeout(timer);
        resolve(otherwise);
      },
    );
  });
}

let session: PlayerSession | null = null;

/** The page's one session. */
export function vizSession(): PlayerSession {
  session ??= new PlayerSession();
  return session;
}

/** For tests. */
export function resetVizSession(): void {
  session?.dispose();
  session = null;
}

