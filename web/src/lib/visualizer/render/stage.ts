/**
 * A place where presets are shown: one canvas in an element of the app, fed by a hub, drawn by the window's ticker.
 * This is what the app, displays, overlays and the desktop app use; see web/docs/VISUALIZER.md.
 *
 * Nothing here throws at the caller: a preset that can't be shown leaves the old one where it was, a preset that hangs
 * is replaced by the lightweight picture, a lost graphics context starts again. The player never notices.
 */
import { glide } from "../analysis/features";
import { copyScalars, createFrame, shareArrays, type AnalysisFrame } from "../analysis/frame";
import type { AnalysisHub, Subscription } from "../analysis/hub";
import { CATALOG, transitionById } from "../scene/catalog";
import { controlsIn, controlWrites } from "../scene/controls";
import { targetIn, withValue, type Lookup } from "../scene/live";
import { normalize, type NormalizeError } from "../scene/normalize";
import { resolvePalette, type PaletteInputs } from "../scene/palette";
import { cleanValue, type ParamValue } from "../scene/schema";
import type { ChoiceTarget } from "../scene/timeline";
import type { Backend, Note, PaletteSpec, PresetDocument, TimelineDocument, TransitionSpec } from "../scene/types";
import { DEFAULT_TRANSITION } from "../transitions/index";
import { backendOrder, capabilities, LITE_REASONS, liteReason, type Capabilities } from "./capabilities";
import { captureSize, toPng, type CaptureOptions } from "./capture";
import type { Compositor, Drawing, FrameInput } from "./compositor";
import { analysisOf, pictureSize, qualityOf, QualityScaler, type ProfileId, type QualitySettings } from "./quality";
import { easeFlow, NothingToShow, SceneRun, type StepInput } from "./run";
import { CALM_MS, DEFAULT_SAFETY, REDUCED_MOTION, REDUCED_SPEED, seenByOthers, type SafetySettings } from "./safety-settings";
import { type Ticker, type Ticking, windowTicker } from "./ticker";
import type { Pointer, Size, StageMedia, StageProblem, TransitionModule } from "./types";
import { LONG_FRAME_S, Watchdog } from "./watchdog";

export const NO_MEDIA: StageMedia = {
  track: null,
  next: null,
  artwork: null,
  artworkUrl: null,
  lyrics: null,
  video: null,
  fonts: { display: "sans-serif", body: "sans-serif" },
  insets: { top: 0, right: 0, bottom: 0, left: 0 },
  image: () => Promise.resolve(null),
};

export type StageState =
  /** Nothing to show yet. */
  | "empty"
  | "starting"
  | "running"
  /** Playback or the stage is paused; the last picture stays. */
  | "paused"
  /** One still picture, because of reduced motion. */
  | "still"
  /** The preset was too much for this device; the lightweight picture runs. */
  | "stopped"
  | "disposed";

export interface StageStatus {
  state: StageState;
  backend: Backend | null;
  /** What `show` was given as `ref`. */
  ref: string | null;
  name: string | null;
  problems: readonly StageProblem[];
  /** For "stopped", and when a preset couldn't be shown: a sentence for people. */
  reason: string | null;
  /** Why the lightweight picture runs although nothing went wrong (Battery saver, no graphics card), or null. */
  lite: string | null;
}

export interface StageStats {
  fps: number;
  /** Main-thread milliseconds per frame. */
  frameMs: number;
  /** Graphics card milliseconds per frame, where the browser tells. */
  gpuMs: number | null;
  /** Pixels per CSS pixel. */
  scale: number;
  width: number;
  height: number;
  backend: Backend | null;
  /** Frames that came late. */
  dropped: number;
  /** The scaler has cut the quality. */
  reduced: boolean;
  /** GL objects alive. */
  objects: number;
}

export interface ShowOptions {
  /** Names the preset for the watchdog and the status: "builtin:aurora", "preset:<uuid>". */
  ref?: string;
  /** Instead of the preset's own. */
  transition?: TransitionSpec;
  /** The person chose exactly this one: with reduced motion it then moves (slowly) even when it is a wild one. */
  deliberate?: boolean;
  /**
   * When the change starts: at once (the default), on the next beat (then the transition lasts whole beats), or when
   * the track changes (`setMedia` with another track). The new preset is ready by then. Waits at most
   * `BEAT_WAIT_S` for a beat and until the song would have ended for a track; another `show` ends the wait.
   */
  at?: "now" | "beat" | "track";
}

/** Longest wait for a beat: with no rhythm to be found, the change comes anyway. */
export const BEAT_WAIT_S = 2;
/** Longest wait for another track, when the song's end isn't known. */
const TRACK_WAIT_S = 600;

/** A transition's length in whole beats, as near as can be to the seconds asked for. */
export function onBeats(seconds: number, bpm: number | null): number {
  if (!bpm || !(bpm > 0) || !(seconds > 0)) return seconds;
  const beat = 60 / bpm;
  return Math.min(10, Math.max(1, Math.round(seconds / beat)) * beat);
}

export interface ShowResult {
  shown: boolean;
  /** Another `show` came first; nothing is wrong. */
  superseded?: boolean;
  error?: NormalizeError | { code: "nothing_to_show" | "failed" | "disposed"; message: string };
  notes: Note[];
  problems: StageProblem[];
}

/** What the stage takes from the browser; tests and the lab bring their own. */
export interface StageEnv {
  ticker: Ticker;
  watchdog: Watchdog;
  capabilities(): Capabilities;
  canvas(): HTMLCanvasElement;
  pixelRatio(): number;
  /** Calls back with the element's CSS size, now and whenever it changes. */
  observeSize(element: HTMLElement, listener: (width: number, height: number) => void): () => void;
  /** Calls back when the element scrolls in or out of view. */
  observeView(element: HTMLElement, listener: (visible: boolean) => void): () => void;
  now(): number;
}

export interface StageOptions {
  hub: AnalysisHub;
  media?: Partial<StageMedia>;
  quality?: ProfileId | QualitySettings;
  /** Cuts the quality by itself while frames stay late. Default true. */
  adaptive?: boolean;
  safety?: SafetySettings;
  /** The person's choice for this device. */
  backend?: Backend | "auto";
  /** No background color and no background layers, for overlays. Keeps the flash limiter on. */
  transparent?: boolean;
  /** Seen by others: a display, a TV, a picture in a stream. The flash limiter can't be switched off then. */
  shared?: boolean;
  /** Keeps the analysis going while the page is hidden (a display or lights are fed from here). */
  keepAlive?: boolean;
  /** The person's own colors instead of the preset's; same shape as a preset's palette. */
  palette?: PaletteSpec | null;
  paletteInputs?: PaletteInputs;
  timeline?: TimelineDocument | null;
  onStatus?(status: StageStatus): void;
  /** A timeline says: now this preset, these colors, this transition. */
  onChoice?(target: ChoiceTarget, value: string): void;
  env?: Partial<StageEnv>;
  lookup?: Lookup;
}

function browserEnv(): StageEnv {
  return {
    ticker: windowTicker(),
    watchdog: new Watchdog(),
    capabilities: () => capabilities(),
    canvas: () => document.createElement("canvas"),
    pixelRatio: () => window.devicePixelRatio,
    observeSize(element, listener) {
      listener(element.clientWidth, element.clientHeight);
      const observer = new ResizeObserver(([entry]) => listener(entry.contentRect.width, entry.contentRect.height));
      observer.observe(element);
      return () => observer.disconnect();
    },
    observeView(element, listener) {
      const observer = new IntersectionObserver(([entry]) => listener(entry.isIntersecting));
      observer.observe(element);
      return () => observer.disconnect();
    },
    now: () => performance.now(),
  };
}

const RESTORE_WAIT_MS = 3000;
const LOSSES_WITHIN_MS = 60_000;
/** After a change nothing may still be moving for this long before the picture rests. */
const SETTLE_S = 1.6;
/** While a paused stage rests, it looks this often whether playback goes on. */
const LOOK_EVERY_MS = 400;
/** Seconds after a start in which late frames don't count against the quality. */
const SCALER_GRACE_S = 2;

const NOTHING = new Float32Array(0);

interface Shown {
  doc: PresetDocument;
  ref: string | null;
  deliberate: boolean;
  still: boolean;
}

/** Somebody wants no motion, and this preset has a lot of it that nobody asked for. */
const standsStill = (doc: PresetDocument, safety: SafetySettings, deliberate: boolean) => safety.motion === "reduced" && doc.accessibility.motion === "high" && !deliberate;

export class Stage {
  private readonly env: StageEnv;
  private readonly hub: AnalysisHub;
  private readonly lookup: Lookup;
  private readonly watchdog: Watchdog;
  private container: HTMLElement | null = null;
  private compositor: Compositor | null = null;
  private current: SceneRun | null = null;
  private next: SceneRun | null = null;
  private transition: { module: TransitionModule; seconds: number; elapsed: number; live: boolean } | null = null;
  private shown: Shown | null = null;
  private sub: Subscription | null = null;
  private readonly entry: { wake(): boolean; remove(): void };
  private readonly stopWatching: (() => void)[] = [];
  private lookTimer: ReturnType<typeof setTimeout> | null = null;

  private media: StageMedia;
  private safety: SafetySettings;
  private base: QualitySettings;
  private quality: QualitySettings;
  private adaptive: boolean;
  private readonly scaler = new QualityScaler();
  private preferred: Backend | "auto";
  /** Backends that failed here are not tried again. */
  private readonly unusable = new Set<Backend>();
  private readonly losses: number[] = [];
  private strained = false;
  private transparent: boolean;
  private palette: PaletteSpec | null;
  private paletteInputs: PaletteInputs;
  private timeline: TimelineDocument | null;

  private css = { width: 0, height: 0 };
  private size: Size = { width: 1, height: 1, aspect: 1, ratio: 1 };
  private inView = true;
  private paused = false;
  private disposed = false;
  private last = Number.NaN;
  private flow = 0;
  /** Seconds since something was changed from outside. */
  private settled = 0;
  private age = 0;
  private readonly view = createFrame(1024);
  /** The view's own arrays, while the intensity is below 1. */
  private readonly scaled: Record<"spectrum" | "left" | "right" | "wave" | "waveLeft" | "waveRight" | "bands", Float32Array> = {
    spectrum: NOTHING,
    left: NOTHING,
    right: NOTHING,
    wave: NOTHING,
    waveLeft: NOTHING,
    waveRight: NOTHING,
    bands: NOTHING,
  };
  private calmBeat = 0;
  private calmOnset = 0;
  private beats = 0;
  private onsets = 0;
  private readonly pointer: Pointer = { x: 0, y: 0, pressed: false, active: false };
  private readonly step: StepInput;
  private readonly input: FrameInput;
  private drawing: Drawing | null = null;
  private readonly timing = { fps: 0, frameMs: 0, dropped: 0 };
  private failures = 0;

  private work: Promise<unknown> = Promise.resolve();
  /** `safety` as others may see it. */
  private outward: SafetySettings;
  private readonly streams: MediaStream[] = [];
  /** A `show` that waits for the next beat or track. */
  private waiting: { at: "beat" | "track"; track: string | null; run: SceneRun; go: () => void } | null = null;
  private showing = 0;
  private updating = 0;
  private problems: StageProblem[] = [];
  private state: StageState = "empty";
  private reason: string | null = null;
  /** For Battery saver, which draws the lightweight picture. */
  private battery: boolean;
  private liteText: string | null = null;

  constructor(
    container: HTMLElement | null,
    private readonly options: StageOptions,
  ) {
    this.env = { ...(options.env && ENV_KEYS.every((key) => options.env![key]) ? ({} as StageEnv) : browserEnv()), ...options.env };
    this.hub = options.hub;
    this.lookup = options.lookup ?? CATALOG;
    this.watchdog = this.env.watchdog;
    this.media = { ...NO_MEDIA, ...options.media };
    this.safety = options.safety ?? DEFAULT_SAFETY;
    this.outward = seenByOthers(this.safety);
    this.base = this.quality = settingsOf(options.quality ?? "balanced");
    this.battery = options.quality === "battery";
    this.adaptive = options.adaptive ?? true;
    this.preferred = options.backend ?? "auto";
    this.transparent = options.transparent ?? false;
    this.palette = options.palette ?? null;
    this.paletteInputs = options.paletteInputs ?? {};
    this.timeline = options.timeline ?? null;
    this.step = { frame: this.view, dt: 0, scale: 0, calmMs: 0, beat: false, onset: false, size: this.size, quality: this.quality, media: this.media, pointer: this.pointer, motion: 1 };
    this.input = { frame: this.view, dt: 0, media: this.media, quality: this.quality, safety: this.safety, transparent: this.transparent };
    const ticking: Ticking = {
      maxFps: this.quality.maxFps,
      keepAlive: options.keepAlive,
      tick: (now, hidden) => this.tick(now, hidden),
      visibility: (hidden) => {
        if (hidden) this.watchdog.stop();
        this.last = Number.NaN;
        if (hidden && !options.keepAlive) this.listen(false);
        else this.wake();
      },
    };
    Object.defineProperty(ticking, "maxFps", { get: () => this.quality.maxFps });
    this.entry = this.env.ticker.add(ticking);
    if (typeof window !== "undefined") {
      const leave = () => this.watchdog.stop();
      window.addEventListener("pagehide", leave);
      this.stopWatching.push(() => window.removeEventListener("pagehide", leave));
    }
    this.attach(container);
  }

  // What the app calls -----------------------------------------------------------------------------------------------

  /** The document as it is on screen, with every edit. */
  get document(): PresetDocument | null {
    return this.shown?.doc ?? null;
  }
  /**
   * The ids of the preset's controls that change the picture as it is drawn now. Fewer than `document.controls` while a
   * simpler version is drawn (no WebGL 2), none in the lightweight picture: a page offers only these, so no control is without effect.
   */
  get controls(): readonly string[] {
    const doc = this.shown?.doc;
    if (!doc || this.compositor?.backend === "lite") return [];
    const run = this.next ?? this.current;
    return run ? controlsIn(doc.controls, run.scene, this.lookup) : doc.controls.map((control) => control.id);
  }
  /** The canvas (or the lightweight picture's element), for a label. Changes with the backend. */
  get element(): HTMLElement | null {
    return this.compositor?.canvas ?? null;
  }
  get status(): StageStatus {
    return { state: this.state, backend: this.compositor?.backend ?? null, ref: this.shown?.ref ?? null, name: this.shown?.doc.meta.name ?? null, problems: this.problems, reason: this.reason, lite: this.compositor?.backend === "lite" && !this.strained ? this.liteText : null };
  }

  /** Shows a preset (any value: it is checked first). Resolves when it is on screen or can't be. Never rejects. */
  show(preset: unknown, options: ShowOptions = {}): Promise<ShowResult> {
    const mine = (this.showing += 1);
    this.updating += 1;
    // One that waits for its moment is out of date now.
    this.release();
    const track = this.media.track?.id ?? null;
    return this.enqueue(async () => {
      if (mine !== this.showing) return { shown: false, superseded: true, notes: [], problems: [] };
      const { doc, notes, error } = normalize(preset, this.lookup);
      if (!doc) {
        this.say(this.state, error.message);
        return { shown: false, error, notes, problems: [] };
      }
      const ref = options.ref ?? null;
      const problems: StageProblem[] = [];
      this.watchdog.start(ref ?? doc.meta.name);
      if (!this.current) this.say("starting", null);
      try {
        // The lightweight picture was only for the preset that hung.
        if (this.strained) this.close();
        this.strained = false;
        const run = await this.build(doc, problems);
        if (mine !== this.showing) {
          run.dispose();
          return { shown: false, superseded: true, notes, problems };
        }
        let transition = options.transition ?? doc.scene.transition ?? DEFAULT_TRANSITION;
        if (this.current && (options.at === "beat" || options.at === "track")) {
          await this.moment(options.at, track, run);
          if (mine !== this.showing || this.disposed) {
            run.dispose();
            return { shown: false, superseded: true, notes, problems };
          }
          if (options.at === "beat") transition = { ...transition, duration: onBeats(transition.duration, this.view.bpm) };
        }
        const deliberate = options.deliberate ?? false;
        const still = standsStill(doc, this.safety, deliberate);
        await this.bring(run, still, transition);
        this.shown = { doc, ref, deliberate, still };
        this.problems = problems;
        this.scaler.reset();
        this.applyQuality();
        this.age = 0;
        this.say("running", null);
        this.changed();
        return { shown: true, notes, problems };
      } catch (failure) {
        if (this.disposed) return { shown: false, error: { code: "disposed", message: "" }, notes, problems };
        this.watchdog.stop();
        const known = failure instanceof NothingToShow;
        const message = known ? failure.message : "The preset couldn’t be started.";
        if (known) problems.push(...failure.problems);
        this.say(this.current ? "running" : "empty", message);
        return { shown: false, error: { code: known ? "nothing_to_show" : "failed", message }, notes, problems };
      }
    });
  }

  /** Another version of the preset on screen, from an editor: what didn't change keeps running. */
  update(preset: unknown): Promise<ShowResult> {
    const mine = (this.updating += 1);
    return this.enqueue(async () => {
      if (mine !== this.updating || !this.shown || !this.current) return { shown: false, superseded: true, notes: [], problems: [] };
      const { doc, notes, error } = normalize(preset, this.lookup);
      if (!doc) return { shown: false, error, notes, problems: [] };
      const run = this.next ?? this.current;
      const problems: StageProblem[] = [];
      this.sayProblem = (problem) => problems.push(problem);
      try {
        await run.update(doc, resolvePalette(this.palette ?? doc.scene.palette, this.paletteInputs));
        this.shown = { ...this.shown, doc };
        this.problems = problems;
        this.say(this.state, null);
        this.changed();
        return { shown: true, notes, problems };
      } catch (failure) {
        const known = failure instanceof NothingToShow;
        if (known) problems.push(...failure.problems);
        return { shown: false, error: { code: known ? "nothing_to_show" : "failed", message: known ? failure.message : "The change couldn’t be shown." }, notes, problems };
      } finally {
        this.sayProblem = (problem) => this.addProblem(problem);
      }
    });
  }

  /** Sets one value while the preset runs: "layers.bars.params.gap". Also changes `document`. */
  set(path: string, value: ParamValue): boolean {
    const { shown } = this;
    const found = shown && targetIn(shown.doc.scene, path, this.lookup);
    if (!shown || !found) return false;
    const clean = cleanValue(found.spec, value);
    const doc = { ...shown.doc, scene: withValue(shown.doc.scene, path, clean) };
    if (doc.fallback && targetIn(doc.fallback, path, this.lookup)) doc.fallback = withValue(doc.fallback, path, clean);
    const run = this.next ?? this.current;
    this.shown = { ...shown, doc };
    // Code and the like need a new instance.
    if (!run?.set(path, clean)) void this.update(doc);
    this.changed();
    return true;
  }

  /** Moves one of the preset's controls. */
  setControl(id: string, value: ParamValue): boolean {
    const control = this.shown?.doc.controls.find((c) => c.id === id);
    if (!control) return false;
    return controlWrites(control, value).map((write) => this.set(write.path, write.value)).some(Boolean);
  }

  setQuality(quality: ProfileId | QualitySettings, custom?: Partial<QualitySettings>): void {
    this.base = typeof quality === "string" ? qualityOf(quality, custom) : { ...quality };
    this.scaler.reset();
    this.applyQuality();
    const battery = quality === "battery";
    if (battery === this.battery) return;
    this.battery = battery;
    const caps = this.env.capabilities();
    // Into or out of the lightweight picture, when it's the way of drawing that changes.
    if (this.compositor && (this.compositor.backend === "lite") !== (liteReason(caps, this.preferred, battery) !== null) && !this.strained) void this.rebuild();
  }
  setAdaptive(adaptive: boolean): void {
    this.adaptive = adaptive;
    this.scaler.reset();
    this.applyQuality();
  }
  setSafety(safety: SafetySettings): void {
    const before = this.safety;
    this.safety = this.input.safety = safety;
    this.outward = seenByOthers(safety);
    if (this.shown) this.shown = { ...this.shown, still: standsStill(this.shown.doc, safety, this.shown.deliberate) };
    if (before.brightness !== safety.brightness && this.compositor?.backend === "lite") this.compositor.reset();
    this.changed();
  }
  /** The person's own colors, or null for the preset's. */
  setPalette(palette: PaletteSpec | null, inputs?: PaletteInputs): void {
    this.palette = palette;
    if (inputs) this.paletteInputs = inputs;
    const spec = palette ?? this.shown?.doc.scene.palette;
    if (!spec) return;
    for (const run of [this.current, this.next]) run?.palette.set(resolvePalette(spec, this.paletteInputs));
    this.changed();
  }
  /** Colors of the cover, the theme … of what plays now. */
  setPaletteInputs(inputs: PaletteInputs): void {
    this.setPalette(this.palette, inputs);
  }
  setMedia(media: Partial<StageMedia>): void {
    if (this.waiting?.at === "track" && media.track !== undefined && (media.track?.id ?? null) !== this.waiting.track) this.release();
    this.media = { ...this.media, ...media };
    this.step.media = this.input.media = this.media;
    for (const run of [this.current, this.next]) run?.setMedia(this.media);
    this.changed();
  }
  setTimeline(timeline: TimelineDocument | null): void {
    this.timeline = timeline;
    for (const run of [this.current, this.next]) run?.setTimeline(timeline);
    this.changed();
  }
  setTransparent(transparent: boolean): void {
    this.transparent = this.input.transparent = transparent;
    this.changed();
  }
  /** −1…1 from the center, y up. `active: false` when the pointer left, or the person doesn't want reactions. */
  setPointer(x: number, y: number, pressed: boolean, active: boolean): void {
    Object.assign(this.pointer, { x, y, pressed, active });
  }
  /** Another way of drawing; shows the same preset again. */
  async setBackend(backend: Backend | "auto"): Promise<void> {
    if (backend === this.preferred) return;
    this.preferred = backend;
    this.unusable.clear();
    await this.rebuild();
  }

  /** Moves the picture into another element without restarting it; null takes it off the page and stops drawing. */
  attach(container: HTMLElement | null): void {
    if (container === this.container || this.disposed) return;
    for (const stop of this.hostWatchers.splice(0)) stop();
    this.container = container;
    this.inView = container !== null;
    if (!container) {
      this.compositor?.canvas.remove();
      return;
    }
    if (this.compositor) container.append(this.compositor.canvas);
    this.hostWatchers.push(
      this.env.observeSize(container, (width, height) => {
        this.css = { width, height };
        this.measure();
        this.changed();
      }),
      this.env.observeView(container, (visible) => {
        this.inView = visible;
        if (visible) this.wake();
      }),
    );
  }

  /** The picture stays, nothing is computed. */
  pause(): void {
    this.paused = true;
    this.listen(false);
    if (this.state === "running") this.say("paused", null);
  }
  resume(): void {
    this.paused = false;
    this.wake();
  }
  /** Something changed that the stage can't see: playback started, for instance. */
  wake(): void {
    if (this.disposed || this.paused) return;
    if (this.lookTimer) clearTimeout(this.lookTimer);
    this.lookTimer = null;
    // The time it stood still isn't a slow frame.
    if (this.entry.wake()) this.last = Number.NaN;
  }

  stats(): StageStats {
    return {
      fps: this.timing.fps,
      frameMs: this.timing.frameMs,
      gpuMs: this.compositor?.gpuMs ?? null,
      scale: this.size.ratio,
      width: this.size.width,
      height: this.size.height,
      backend: this.compositor?.backend ?? null,
      dropped: this.timing.dropped,
      reduced: this.scaler.reduced,
      objects: this.compositor?.gl?.live ?? 0,
    };
  }

  /** The picture of this moment as a PNG, drawn again in the wanted size. Rejects with a sentence for people. */
  async capture(options: CaptureOptions): Promise<Blob> {
    const run = this.next ?? this.current;
    const { compositor } = this;
    if (!run || !compositor || compositor.backend === "lite") throw new Error("There is no picture to save.");
    const { width, height } = captureSize(options, compositor.gl?.caps.maxTexture ?? 0);
    const before = this.size;
    let pixels: Uint8ClampedArray<ArrayBuffer> | null = null;
    try {
      run.resize({ width, height, aspect: width / height, ratio: (before.ratio * height) / before.height });
      this.step.size = run.ctx.size = { width, height, aspect: width / height, ratio: (before.ratio * height) / before.height };
      this.step.dt = 0;
      run.step(this.step);
      pixels = compositor.read({ current: run, next: null, transition: null }, { ...this.input, dt: 0, transparent: options.transparent ?? this.transparent, without: options.without }, width, height);
    } finally {
      this.step.size = before;
      run.resize(before);
      this.changed();
    }
    if (!pixels) throw new Error("There is no picture to save.");
    return toPng(pixels, width, height);
  }

  /** What is on the canvas as a video stream without sound, or null where the browser can't. Stop its tracks when done. */
  stream(fps = 30): MediaStream | null {
    const canvas = this.compositor?.canvas;
    if (!(canvas instanceof HTMLCanvasElement) || typeof canvas.captureStream !== "function") return null;
    const stream = canvas.captureStream(fps);
    // While it records, the limiter works even for somebody who switched it off.
    this.streams.push(stream);
    return stream;
  }

  /** The safety settings that apply to the picture now. */
  private safetyNow(): SafetySettings {
    const { streams } = this;
    for (let i = streams.length - 1; i >= 0; i -= 1) {
      const tracks = streams[i].getVideoTracks();
      if (!tracks.some((track) => track.readyState === "live")) streams.splice(i, 1);
    }
    return this.options.shared || this.transparent || streams.length > 0 ? this.outward : this.safety;
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.showing += 1;
    this.updating += 1;
    // What waits for its moment goes now, not after the promise's turn.
    this.waiting?.run.dispose();
    this.release();
    this.watchdog.stop();
    this.entry.remove();
    this.listen(false);
    if (this.lookTimer) clearTimeout(this.lookTimer);
    for (const stop of [...this.hostWatchers.splice(0), ...this.stopWatching.splice(0)]) stop();
    this.close();
    this.container = null;
    this.say("disposed", null);
  }

  // Backends ---------------------------------------------------------------------------------------------------------

  private readonly hostWatchers: (() => void)[] = [];
  private unhook: (() => void) | null = null;

  /** Resolves on the next beat or track change, or when waiting longer makes no sense. */
  private moment(at: "beat" | "track", track: string | null, run: SceneRun): Promise<void> {
    const { view } = this;
    // Nothing plays: no beat will come. Or the track changed while the preset was made ready.
    if (at === "beat" ? this.paused || !view.playing : (this.media.track?.id ?? null) !== track) return Promise.resolve();
    const left = at === "beat" ? BEAT_WAIT_S : view.duration > 0 ? Math.max(0, view.duration - view.position) + 2 : TRACK_WAIT_S;
    return new Promise((go) => {
      const timer = setTimeout(() => this.release(), left * 1000);
      this.waiting = {
        at,
        track,
        run,
        go: () => {
          clearTimeout(timer);
          go();
        },
      };
    });
  }

  private release(): void {
    const { waiting } = this;
    this.waiting = null;
    waiting?.go();
  }

  private enqueue(work: () => Promise<ShowResult>): Promise<ShowResult> {
    const result = this.work.then(() => (this.disposed ? { shown: false, error: { code: "disposed" as const, message: "" }, notes: [], problems: [] } : work()));
    this.work = result.catch(() => undefined);
    return result;
  }

  /** Lets go of everything that draws. */
  private close(): void {
    this.current?.dispose();
    this.next?.dispose();
    this.current = this.next = this.transition = this.drawing = null;
    this.unhook?.();
    this.unhook = null;
    this.compositor?.canvas.remove();
    this.compositor?.dispose();
    this.compositor = null;
  }

  /** The best way of drawing that works here. */
  private async open(): Promise<Compositor> {
    if (this.compositor) return this.compositor;
    const caps = this.env.capabilities();
    const lite = liteReason(caps, this.preferred, this.battery);
    this.liteText = lite && LITE_REASONS[lite];
    const order: Backend[] = this.strained || lite ? ["lite"] : backendOrder(caps, this.preferred).filter((b) => !this.unusable.has(b));
    for (const backend of order) {
      let compositor: Compositor | null = null;
      try {
        // Only the one that's used is loaded.
        if (backend === "webgl2") compositor = await (await import("./compositor-gl")).GlCompositor.create(this.env.canvas());
        else if (backend === "canvas2d") compositor = new (await import("./compositor-2d")).Canvas2dCompositor(this.env.canvas());
        else compositor = new (await import("./lite")).LiteCompositor();
      } catch {
        // Blocked, broken or lost while starting: the next one.
      }
      if (this.disposed) {
        compositor?.dispose();
        throw new Error("disposed");
      }
      if (!compositor) {
        this.unusable.add(backend);
        continue;
      }
      this.compositor = compositor;
      Object.assign(compositor.canvas.style, { position: "absolute", inset: "0", width: "100%", height: "100%", display: compositor.backend === "lite" ? "flex" : "block" });
      if (compositor.backend === "webgl2") this.watchContext(compositor);
      this.container?.append(compositor.canvas);
      this.measure();
      compositor.resize(this.size.width, this.size.height);
      return compositor;
    }
    throw new Error("Nothing can be drawn here.");
  }

  private watchContext(compositor: Compositor): void {
    const { canvas, gl } = compositor;
    const lost = (event: Event) => {
      event.preventDefault();
      gl!.lost = true;
      void this.recover();
    };
    canvas.addEventListener("webglcontextlost", lost);
    this.unhook = () => canvas.removeEventListener("webglcontextlost", lost);
  }

  /** The graphics context is gone (driver restart, too many tabs): the same preset again; the second time in a minute without WebGL. */
  private async recover(): Promise<void> {
    const now = this.env.now();
    this.losses.push(now);
    const canvas = this.compositor?.canvas;
    const often = this.losses.filter((at) => now - at < LOSSES_WITHIN_MS).length >= 2;
    if (often) this.unusable.add("webgl2");
    else if (canvas)
      await new Promise<void>((done) => {
        const timer = setTimeout(done, RESTORE_WAIT_MS);
        canvas.addEventListener("webglcontextrestored", () => (clearTimeout(timer), done()), { once: true });
      });
    await this.rebuild();
  }

  /** Shows what was shown on a new compositor. */
  private async rebuild(): Promise<void> {
    const { shown } = this;
    await this.work;
    if (this.disposed) return;
    this.close();
    if (!shown) return;
    const { shown: worked, superseded, error } = await this.show(this.shown?.doc ?? shown.doc, { ref: shown.ref ?? undefined, transition: { type: "cut", duration: 0 }, deliberate: shown.deliberate });
    // What only WebGL can draw, without WebGL: the lightweight picture rather than nothing.
    if (!worked && !superseded && !this.disposed) await this.giveUp(error?.message ?? "The preset couldn’t be started.");
  }

  // Presets ----------------------------------------------------------------------------------------------------------

  private sayProblem = (problem: StageProblem): void => this.addProblem(problem);

  private addProblem(problem: StageProblem): void {
    if (this.problems.some((p) => p.path === problem.path && p.code === problem.code && p.message === problem.message)) return;
    this.problems = [...this.problems, problem].slice(-20);
    this.say(this.state, this.reason);
  }

  private async build(doc: PresetDocument, problems: StageProblem[]): Promise<SceneRun> {
    const compositor = await this.open();
    let building = true;
    const run = await SceneRun.build({
      doc,
      backend: compositor.backend,
      gl: compositor.gl,
      size: this.size,
      quality: this.quality,
      media: this.media,
      palette: resolvePalette(this.palette ?? doc.scene.palette, this.paletteInputs),
      timeline: this.timeline,
      lookup: this.lookup,
      onProblem: (problem) => (building ? void problems.push(problem) : this.sayProblem(problem)),
      onChoice: (target, value) => this.options.onChoice?.(target, value),
    });
    building = false;
    if (this.disposed || compositor !== this.compositor) {
      run.dispose();
      throw new Error("disposed");
    }
    return run;
  }

  /** Puts a finished preset on screen, with a transition from the one that is there. */
  private async bring(run: SceneRun, still: boolean, wanted: TransitionSpec): Promise<void> {
    if (still) this.warmUp(run);
    this.finishTransition();
    const calm = this.safety.motion === "reduced" || this.safety.flashing === "reduced";
    const type = calm ? "crossfade" : wanted.type;
    // A short, plain fade: no movement, and no change quick enough to count as a flash.
    const seconds = calm ? Math.min(1.5, Math.max(1, wanted.duration)) : wanted.duration;
    if (this.current && type !== "cut" && seconds > 0.05 && !this.paused && this.compositor!.backend !== "lite") {
      try {
        const way = await (transitionById(type) ?? transitionById("crossfade"))!.load();
        await this.compositor!.prepare(way);
        this.next = run;
        this.transition = { module: way, seconds, elapsed: 0, live: this.quality.liveTransitions };
        return;
      } catch {
        // A transition that doesn't work is no reason not to change.
      }
    }
    this.current?.dispose();
    this.current = run;
  }

  /** A wild preset for somebody who wants no motion: a few seconds in, then it stands. */
  private warmUp(run: SceneRun): void {
    const quiet = createFrame(1024);
    const step = { ...this.step, frame: quiet, dt: 0.1, scale: 1, beat: false, onset: false };
    for (let i = 0; i < 40; i += 1) run.step(step);
  }

  private finishTransition(): void {
    if (!this.next) return;
    this.current?.dispose();
    this.current = this.next;
    this.next = this.transition = null;
  }

  // Frames -----------------------------------------------------------------------------------------------------------

  /** Connects to the analysis, or lets go of it. */
  private listen(on: boolean): void {
    if (!on) {
      this.sub?.stop();
      this.sub = null;
      return;
    }
    const run = this.next ?? this.current;
    if (!run) return;
    const lite = this.compositor?.backend === "lite";
    const analysis = analysisOf(this.quality);
    const needs = { ...(lite ? { spectrum: true, levels: true } : run.needs), ...analysis, rate: Math.min(analysis.rate, lite ? 30 : Infinity) };
    if (this.sub) this.sub.setNeeds(needs);
    else this.sub = this.hub.subscribe(needs);
  }

  /** Something is different: look at what is needed, and draw even when the music stands still. */
  private changed(): void {
    this.settled = 0;
    if (this.sub) this.listen(true);
    this.wake();
  }

  private applyQuality(): void {
    this.quality = this.scaler.apply(this.base);
    this.step.quality = this.input.quality = this.quality;
    for (const run of [this.current, this.next]) run?.setQuality(this.quality);
    this.measure();
    this.changed();
  }

  private measure(): void {
    const { width, height } = this.css;
    if (width <= 0 || height <= 0) return;
    const { width: w, height: h, ratio } = pictureSize(width, height, this.env.pixelRatio(), this.quality, this.scaler.scale, this.compositor?.gl?.caps.maxTexture ?? 8192);
    if (w === this.size.width && h === this.size.height && ratio === this.size.ratio) return;
    this.size = { width: w, height: h, aspect: w / h, ratio };
    this.step.size = this.size;
    this.compositor?.resize(w, h);
    for (const run of [this.current, this.next]) run?.resize(this.size);
  }

  private tick(now: number, hidden: boolean): boolean {
    if (this.disposed || this.paused || !this.current || !this.compositor) return false;
    if (hidden || (!this.inView && this.options.keepAlive)) {
      this.listen(true);
      this.hub.frame(now);
      return true;
    }
    if (!this.inView || !this.container) {
      this.listen(false);
      return false;
    }
    if (this.compositor.gl?.lost) return false;
    if (!this.sub) this.listen(true);
    const interval = Number.isNaN(this.last) ? 0 : (now - this.last) / 1000;
    this.last = now;
    const start = this.env.now();
    let moving = true;
    try {
      moving = this.draw(now, Math.min(0.1, interval));
      this.failures = 0;
    } catch {
      this.failures += 1;
      if (this.failures >= 3) {
        void this.giveUp("The preset stopped with an error.");
        return false;
      }
    }
    this.watch(interval, this.env.now() - start);
    if (moving) return true;
    this.rest();
    return false;
  }

  /** Playback is paused and the picture has come to a halt: nothing runs, except a look now and then. */
  private rest(): void {
    this.listen(false);
    this.watchdog.stop();
    if (this.shown?.still) return this.say("still", null);
    if (this.state === "running") this.say("paused", null);
    if (this.lookTimer) clearTimeout(this.lookTimer);
    const look = () => {
      this.lookTimer = null;
      if (this.disposed || this.paused) return;
      if (this.hub.playing) this.wake();
      // Somebody moved to another place in the song, or a clock goes on.
      else if (Math.abs((this.hub.position ?? 0) - this.view.position) > 0.05 || this.current?.outdated()) this.changed();
      else this.lookTimer = setTimeout(look, LOOK_EVERY_MS);
    };
    this.lookTimer = setTimeout(look, LOOK_EVERY_MS);
  }

  /** Draws a frame. False when the next one would look the same. */
  private draw(now: number, dt: number): boolean {
    const { step, input } = this;
    const safety = (input.safety = this.safetyNow());
    const still = this.shown?.still ?? false;
    const frame = this.hub.frame(now);
    this.look(frame, dt);
    this.flow = easeFlow(this.flow, frame.playing && !still, dt);
    this.settled += dt;
    this.age += dt;
    if ((this.state === "paused" || this.state === "still") && frame.playing && !still) this.say("running", null);

    const reduced = safety.motion === "reduced";
    step.dt = dt;
    step.scale = safety.speed * (reduced ? REDUCED_SPEED : 1) * this.flow;
    step.calmMs = safety.flashing === "reduced" ? CALM_MS : 0;
    step.motion = reduced ? REDUCED_MOTION : 1;
    const beatsBefore = this.beats;
    step.beat = frame.beats !== this.beats && !still;
    step.onset = frame.onsets !== this.onsets && !still;
    this.beats = frame.beats;
    this.onsets = frame.onsets;
    if (this.waiting?.at === "beat" && frame.beats !== beatsBefore) this.release();
    input.dt = dt;

    const { transition } = this;
    if (transition && this.next) {
      transition.elapsed += dt;
      if (transition.elapsed >= transition.seconds) {
        this.finishTransition();
        this.listen(true);
      }
    }
    const { current, next } = this;
    if (!next || this.transition?.live) current!.step(step);
    next?.step(step);
    if (current!.broken && !next) {
      void this.giveUp("The preset stopped with an error.");
      return false;
    }
    this.drawing ??= { current: current!, next: null, transition: null };
    this.drawing.current = current!;
    this.drawing.next = next;
    if (next && this.transition) {
      const t = this.transition.elapsed / this.transition.seconds;
      this.drawing.transition ??= { module: this.transition.module, progress: 0, live: true };
      this.drawing.transition.module = this.transition.module;
      this.drawing.transition.live = this.transition.live;
      this.drawing.transition.progress = t * t * (3 - 2 * t);
    } else this.drawing.transition = null;
    this.compositor!.draw(this.drawing, input);
    return this.flow > 0 || (!still && !this.hub.idle) || this.settled < SETTLE_S || next !== null || current!.palette.gliding;
  }

  /** This stage's view of the shared frame: the person's intensity, and softer beats when flashing is reduced. */
  private look(frame: AnalysisFrame, dt: number): void {
    const { view, safety } = this;
    copyScalars(frame, view);
    shareArrays(frame, view);
    const k = safety.intensity;
    if (k < 1) {
      view.bass *= k;
      view.mid *= k;
      view.treble *= k;
      view.energy *= k;
      view.flux *= k;
      view.beatPulse *= k;
      view.onsetPulse *= k;
      view.rms *= k;
      view.peak *= k;
      const { scaled } = this;
      view.spectrum = scaled.spectrum = times(frame.spectrum, scaled.spectrum, k);
      view.waveform = scaled.wave = times(frame.waveform, scaled.wave, k);
      view.bands = scaled.bands = times(frame.bands, scaled.bands, k);
      const stereo = frame.spectrumL !== frame.spectrum;
      view.spectrumL = stereo ? (scaled.left = times(frame.spectrumL, scaled.left, k)) : view.spectrum;
      view.spectrumR = stereo ? (scaled.right = times(frame.spectrumR, scaled.right, k)) : view.spectrum;
      view.waveformL = stereo ? (scaled.waveLeft = times(frame.waveformL, scaled.waveLeft, k)) : view.waveform;
      view.waveformR = stereo ? (scaled.waveRight = times(frame.waveformR, scaled.waveRight, k)) : view.waveform;
    }
    if (safety.flashing === "reduced") {
      this.calmBeat += (view.beatPulse * 0.6 - this.calmBeat) * glide(dt, 0.25);
      this.calmOnset += (view.onsetPulse * 0.6 - this.calmOnset) * glide(dt, 0.25);
      view.beatPulse = this.calmBeat;
      view.onsetPulse = this.calmOnset;
    }
  }

  /** Times, the quality scaler and the watchdog. */
  private watch(interval: number, ms: number): void {
    const { timing } = this;
    timing.frameMs = timing.frameMs === 0 ? ms : timing.frameMs + (ms - timing.frameMs) * 0.1;
    if (interval <= 0) return;
    timing.fps = timing.fps === 0 ? 1 / interval : timing.fps + (1 / interval - timing.fps) * 0.05;
    if (interval > 1.8 / this.quality.maxFps) timing.dropped += 1;
    const gpu = this.compositor?.gpuMs ?? null;
    // Late frames while neither processor nor graphics card had much to do for us are somebody else's.
    const ours = gpu === null || gpu > 50 || ms > interval * 300;
    if (this.watchdog.frame(ours ? interval : Math.min(interval, LONG_FRAME_S))) {
      void this.giveUp("This preset was too much for this device. A lighter picture runs instead.");
      return;
    }
    if (!this.adaptive || this.age < SCALER_GRACE_S || this.next) return;
    if (this.scaler.push(interval, this.quality.maxFps, gpu === null ? null : Math.max(gpu, timing.frameMs) / 1000)) {
      this.quality = this.scaler.apply(this.base);
      this.step.quality = this.input.quality = this.quality;
      for (const run of [this.current, this.next]) run?.setQuality(this.quality);
      this.measure();
    }
  }

  /** The lightweight picture takes over from a preset that hangs or fails. */
  private async giveUp(reason: string): Promise<void> {
    const { shown } = this;
    if (!shown || this.strained) return;
    this.strained = true;
    this.showing += 1;
    this.close();
    this.say("stopped", reason);
    try {
      this.current = await this.build(shown.doc, []);
      this.failures = 0;
      this.changed();
    } catch {
      // Not even that: the last sentence stays.
    }
  }

  private say(state: StageState, reason: string | null): void {
    this.state = state;
    this.reason = reason;
    try {
      this.options.onStatus?.(this.status);
    } catch {
      // Whoever listens must not stop the picture.
    }
  }
}

const ENV_KEYS: (keyof StageEnv)[] = ["ticker", "watchdog", "capabilities", "canvas", "pixelRatio", "observeSize", "observeView", "now"];

function settingsOf(quality: ProfileId | QualitySettings): QualitySettings {
  return typeof quality === "string" ? qualityOf(quality) : { ...quality };
}

function times(from: Float32Array, to: Float32Array, k: number): Float32Array {
  const out = to.length === from.length ? to : new Float32Array(from.length);
  for (let i = 0; i < from.length; i += 1) out[i] = from[i] * k;
  return out;
}

export function createStage(container: HTMLElement | null, options: StageOptions): Stage {
  return new Stage(container, options);
}
