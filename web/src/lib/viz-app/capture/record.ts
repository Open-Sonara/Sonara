/**
 * Sonara Visualizer (Phase 44): saving a picture or a short clip of the visualizer (§59.43). Never with sound, never
 * touching playback: a picture is the stage's own `capture` (drawn again at the wanted size, the picture on screen goes
 * on), or, when the cover has to stay out, a picture of a second stage that never had it. A clip is recorded from a second
 * stage of its own size off screen, fed by the same analysis, through `MediaRecorder`; the format is checked after the
 * start (R23), its size is watched against the device's memory, and every failure ends in a sentence.
 *
 * Holds no engine code itself: the second stage's engine comes with `import()` when a clip or a picture without the cover
 * is made. A paused song gives a still clip (the stage rests while nothing moves).
 * Not desktop-synced; no `next/*` imports.
 */
import type { AnalysisHub, Backend, PaletteSpec, PresetDocument, SafetySettings, Stage, StageMedia, TimelineDocument } from "@/lib/visualizer";
import type { PaletteInputs } from "@/lib/visualizer/scene/palette";
import { type ClipFormat, type ClipQuality, clipBitrate, type Includes, recordedAs, withoutFor } from "./formats";

/** What a page with a picture lends the capture dialog. */
export interface CaptureSource {
  /** The stage on screen; null while it isn't ready. */
  stage: Stage | null;
  hub: AnalysisHub;
  /** The preset on screen. */
  preset: { ref: string | null; doc: PresetDocument } | null;
  palette: PaletteSpec | null;
  paletteInputs?: PaletteInputs;
  timeline?: TimelineDocument | null;
  safety: SafetySettings;
  /** What the stage was given: the cover, lyrics and video are left out unless ticked. */
  media: Partial<StageMedia>;
  /** The song's title, for the file's name. */
  title: string | null;
  /** How this device draws (its settings), for the second stage a clip is recorded from. */
  backend?: Backend | "auto";
  /** Why the lightweight picture runs on screen (`StageStatus.lite`), or null: it can't be saved, and the dialog says why. */
  lite?: string | null;
  /**
   * Lets the picture on screen rest while a clip records (the dialog covers it), so a slow device gives the clip its
   * frames. Returns how to wake it again. Left out: the picture on screen goes on.
   */
  rest?(): () => void;
}

/** Layers that can draw the cover (their own picture, a blurred background, the song's card, shaders, MilkDrop's textures). */
const COVER_TYPES = new Set(["artwork", "backdrop", "track-info", "image", "shader", "milkdrop", "video"]);

/** Whether the picture has a cover, lyrics, a video or the song's name to leave out (only those get a tick box). */
export function whatIsIn(source: Pick<CaptureSource, "media" | "preset">): Includes {
  const types = new Set<string>();
  const layers = source.preset?.doc.scene.layers ?? [];
  for (const layer of layers) types.add(layer.type);
  const media = source.media;
  // A mask or a parameter may name the cover too.
  const drawsCover = layers.some((l) => COVER_TYPES.has(l.type) || JSON.stringify(l).includes("artwork"));
  return {
    trackInfo: types.has("track-info"),
    cover: Boolean(media.artwork || media.artworkUrl) && drawsCover,
    lyrics: types.has("lyrics") && Boolean(media.lyrics),
    video: types.has("video") && Boolean(media.video),
  };
}

function leftOut(media: Partial<StageMedia>, includes: Includes): Partial<StageMedia> {
  return {
    ...media,
    ...(includes.cover ? {} : { artwork: null, artworkUrl: null }),
    ...(includes.lyrics ? {} : { lyrics: null }),
    // A second stage never gets the page's <video>: two pictures drawing one element is fine, but nothing is shared that
    // wasn't ticked.
    ...(includes.video ? {} : { video: null }),
  };
}

const nextFrame = () => new Promise<void>((done) => requestAnimationFrame(() => done()));
const wait = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((done, fail) => {
    const timer = setTimeout(done, ms);
    signal?.addEventListener("abort", () => {
      clearTimeout(timer);
      fail(new DOMException("Cancelled", "AbortError"));
    });
  });

interface Offscreen {
  stage: Stage;
  /** True once the stage gave up (too heavy, broken): its canvas isn't drawn any more. */
  stopped(): boolean;
  dispose(): void;
}

/** A second stage off screen, `width` × `height` real pixels, showing what the source shows. */
async function offscreenStage(source: CaptureSource, size: { width: number; height: number }, options: { transparent: boolean; includes: Includes; fps?: number }): Promise<Offscreen> {
  const preset = source.preset;
  if (!preset) throw new Error("There is no picture to save yet.");
  const engine = await import("@/lib/visualizer");
  const container = document.createElement("div");
  container.setAttribute("aria-hidden", "true");
  container.dataset.testid = "viz-capture-stage";
  Object.assign(container.style, { position: "fixed", left: "-200000px", top: "0", width: `${size.width}px`, height: `${size.height}px`, pointerEvents: "none", overflow: "hidden" });
  document.body.appendChild(container);
  const quality = { ...engine.PROFILES.high, maxPixels: Math.max(engine.PROFILES.high.maxPixels, size.width * size.height + 1), maxFps: options.fps ?? 60, scale: 1, maxRatio: 1 };
  let state = "empty";
  const stage = engine.createStage(container, {
    onStatus: (status) => {
      state = status.state;
    },
    hub: source.hub,
    safety: source.safety,
    media: leftOut(source.media, options.includes),
    palette: source.palette,
    paletteInputs: source.paletteInputs,
    timeline: source.timeline ?? null,
    transparent: options.transparent,
    backend: source.backend ?? "auto",
    adaptive: false,
    quality,
    keepAlive: true,
    env: {
      pixelRatio: () => 1,
      // Off screen on purpose: it draws anyway.
      observeView: (_element, listener) => {
        listener(true);
        return () => {};
      },
    },
  });
  const dispose = () => {
    stage.dispose();
    container.remove();
  };
  try {
    const shown = await stage.show(preset.doc, { ref: preset.ref ?? undefined, transition: { type: "cut", duration: 0 }, deliberate: true });
    if (!shown.shown) throw new Error(shown.error?.message ?? "This preset can’t be drawn for saving here.");
    if (state === "stopped") throw new Error("This device can’t draw a second picture for saving now.");
  } catch (error) {
    dispose();
    throw error;
  }
  return { stage, stopped: () => state === "stopped", dispose };
}

export interface PictureOptions {
  width: number;
  height: number;
  transparent: boolean;
  includes: Includes;
  signal?: AbortSignal;
}

/** A PNG of the picture at the wanted size. Rejects with a sentence for people. */
export async function capturePicture(source: CaptureSource, options: PictureOptions): Promise<Blob> {
  const without = withoutFor(options.includes);
  const has = whatIsIn(source);
  // The cover can show in more than its own layers (a blurred background, the song's card, shaders): when it has to stay
  // out, a stage that never had it draws the picture.
  if (source.stage && (options.includes.cover || !has.cover)) {
    return source.stage.capture({ width: options.width, height: options.height, transparent: options.transparent, without });
  }
  const preview = fitInside(options.width, options.height, 960);
  const second = await offscreenStage(source, preview, { transparent: options.transparent, includes: options.includes });
  try {
    // Moving things (particles, feedback) need a moment before they look like themselves.
    await wait(1200, options.signal);
    await nextFrame();
    return await second.stage.capture({ width: options.width, height: options.height, transparent: options.transparent, without });
  } finally {
    second.dispose();
  }
}

function fitInside(width: number, height: number, most: number) {
  const k = Math.min(1, most / Math.max(width, height));
  return { width: Math.max(16, Math.round(width * k)), height: Math.max(16, Math.round(height * k)) };
}

export interface ClipOptions {
  width: number;
  height: number;
  fps: number;
  /** Standard when left out. */
  quality?: ClipQuality;
  seconds: number;
  format: ClipFormat;
  transparent: boolean;
  includes: Includes;
  /** Bytes the clip may take in memory. */
  memoryLimit: number;
  signal: AbortSignal;
  onProgress(progress: { seconds: number; bytes: number; slow: boolean }): void;
}

export interface Clip {
  blob: Blob;
  extension: "mp4" | "webm";
  /** Whether the file really kept the transparent background. */
  transparent: boolean;
  /** The device drew fewer frames than asked. */
  slow: boolean;
  /** The browser recorded another format than asked (said so in the dialog). */
  changed: boolean;
}

export class CaptureError extends Error {}

/** Records a clip without sound. Rejects with a sentence (an AbortError when cancelled). */
export async function recordClip(source: CaptureSource, options: ClipOptions): Promise<Clip> {
  if (typeof MediaRecorder === "undefined") throw new CaptureError("This browser can’t record clips.");
  const second = await offscreenStage(source, { width: options.width, height: options.height }, { transparent: options.transparent, includes: options.includes, fps: options.fps });
  let stream: MediaStream | null = null;
  const wake = source.rest?.();
  try {
    await nextFrame();
    stream = second.stage.stream(options.fps);
    if (!stream) throw new CaptureError("This browser can’t record this picture (it isn’t drawn on a canvas here).");
    // Always without sound.
    for (const track of stream.getAudioTracks()) {
      stream.removeTrack(track);
      track.stop();
    }
    let recorder: MediaRecorder;
    try {
      recorder = new MediaRecorder(stream, { mimeType: options.format.mime, videoBitsPerSecond: clipBitrate(options.width, options.height, options.fps, options.quality) });
    } catch {
      throw new CaptureError(`This browser can’t record ${options.format.label} after all. Choose another format.`);
    }
    const chunks: Blob[] = [];
    let bytes = 0;
    let failure: Error | null = null;
    const stopped = new Promise<void>((done) => recorder.addEventListener("stop", () => done(), { once: true }));
    recorder.addEventListener("dataavailable", (event) => {
      if (!event.data.size) return;
      chunks.push(event.data);
      bytes += event.data.size;
      if (bytes > options.memoryLimit && recorder.state !== "inactive") {
        failure = new CaptureError("The clip got too big for this device’s memory, so it was stopped. Try it shorter or smaller.");
        recorder.stop();
      }
    });
    recorder.addEventListener("error", (event) => {
      const message = (event as Event & { error?: { message?: string } }).error?.message;
      failure = new CaptureError(message ? `Recording stopped: ${message}` : "Recording stopped because the browser reported a problem.");
      if (recorder.state !== "inactive") recorder.stop();
    });
    try {
      recorder.start(1000);
    } catch {
      throw new CaptureError(`This browser can’t record ${options.format.label} at this size. Try it smaller or in another format.`);
    }
    const actual = recordedAs(recorder.mimeType || options.format.mime, options.format);
    const started = performance.now();
    const framesAtStart = second.stage.stats().dropped ?? 0;
    let slow = false;
    let hidden = document.hidden;
    let paused = !source.hub.playing;
    await new Promise<void>((done, fail) => {
      let timer = 0;
      const finish = () => {
        window.clearInterval(timer);
        if (recorder.state !== "inactive") recorder.stop();
        done();
      };
      options.signal.addEventListener("abort", () => {
        window.clearInterval(timer);
        if (recorder.state !== "inactive") recorder.stop();
        fail(new DOMException("Cancelled", "AbortError"));
      });
      timer = window.setInterval(() => {
        const elapsed = (performance.now() - started) / 1000;
        const stats = second.stage.stats();
        // After a second, frames well below what was asked mean the clip skips some (a paused song's picture rests: not slow).
        if (source.hub.playing && elapsed > 1.5 && stats.fps > 0 && stats.fps < options.fps * 0.8) slow = true;
        if ((stats.dropped ?? 0) - framesAtStart > options.fps) slow = true;
        hidden ||= document.hidden;
        paused &&= !source.hub.playing;
        options.onProgress({ seconds: Math.min(options.seconds, elapsed), bytes, slow });
        if (second.stopped() && !failure) failure = new CaptureError("This device couldn’t keep drawing the clip, so it stopped. Try it smaller or with fewer frames a second.");
        if (failure || recorder.state === "inactive") finish();
        else if (elapsed >= options.seconds) finish();
      }, 200);
    });
    await stopped;
    if (failure) throw failure;
    const type = recorder.mimeType || options.format.mime;
    const blob = new Blob(chunks, { type: type.split(";")[0] });
    if (!blob.size)
      throw new CaptureError(
        hidden
          ? "Nothing was recorded: the browser doesn’t draw while the tab is in the background. Keep it open while it records."
          : paused
            ? "Nothing was recorded: the song is paused, so the picture stood still. Play it, then record."
            : slow
              ? "Nothing was recorded: this device was too busy drawing to record. Try it smaller or with fewer frames a second."
              : "Nothing was recorded: the browser gave no frames. Try it smaller or in another format.",
      );
    return { blob, extension: actual.extension, transparent: actual.transparent, slow, changed: actual.changed };
  } finally {
    wake?.();
    for (const track of stream?.getTracks() ?? []) track.stop();
    second.dispose();
  }
}

export function isCancel(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}
