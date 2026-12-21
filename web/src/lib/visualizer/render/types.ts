/**
 * What layers, effects and transitions get and give. Implement `LayerModule` in `layers/<type>/layer.ts`; everything a
 * layer may use arrives through `LayerEnv` and `UpdateContext`: nothing here is global.
 */
import type { AnalysisFrame } from "../analysis/frame";
import type { CAMERA_PARAMS } from "../scene/common";
import type { PaletteState } from "../scene/palette";
import type { ParamReader } from "../scene/params";
import type { ParamList } from "../scene/schema";
import type { Backend } from "../scene/types";
import type { GlScope } from "./gl/scope";
import type { GlTexture, RenderTarget } from "./gl/targets";
import type { QualitySettings } from "./quality";

export interface Size {
  /** Pixels of the picture (device pixels × resolution scale). */
  width: number;
  height: number;
  /** width / height */
  aspect: number;
  /** Pixels per CSS pixel: for hairlines and text. */
  ratio: number;
}

/** One line of synced lyrics. The app makes it from its own (`stageLyrics` in lib/viz-app/media.ts). */
export interface MediaLyricsLine {
  start_ms: number;
  end_ms?: number | null;
  text: string;
  /** Their texts join into the line's: each has the space that follows it. */
  words?: { start_ms: number; end_ms?: number | null; text: string }[] | null;
  /** The words' times are a guess the person asked for; the picture says so. */
  estimated?: boolean;
}

/** Parts of the picture, 0–0.45 from each side, that the page covers (a notch, its controls). */
export interface Insets {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

/** What the app shows the engine. The engine fetches nothing by itself. */
export interface StageMedia {
  track: { id: string; title: string; artist: string; album: string | null; durationS: number; year?: number | null; genre?: string | null } | null;
  /** What plays after it. */
  next: { title: string; artist: string } | null;
  /** The cover, decoded; null = none. The app keeps it alive until it gives another. */
  artwork: ImageBitmap | HTMLImageElement | HTMLCanvasElement | null;
  /** The same as an address of this app, for the lite renderer. */
  artworkUrl: string | null;
  /** Lyrics with their credit; null = none, or not wanted. */
  lyrics: { synced: boolean; lines: MediaLyricsLine[]; plain: string | null; offsetMs: number; credit: string | null } | null;
  /** The page's own <video> while it plays the song's video. Read only: never play, pause, seek or move it. */
  video: HTMLVideoElement | null;
  /** Families of the theme, for text: real names (a canvas doesn't know `var(…)`). Give a new object once a font has loaded. */
  fonts: { display: string; body: string };
  /** Text, covers and videos stay out of these; backgrounds don't. */
  insets: Insets;
  /** An image of the preset (`asset:<id>`), decoded, or null. */
  image(id: string): Promise<ImageBitmap | null>;
}

export interface Pointer {
  /** −1…1 from the center; y up. */
  x: number;
  y: number;
  pressed: boolean;
  /** Over the picture, and pointer reactions are allowed. */
  active: boolean;
}

/** One frame, for `update`. The object is reused: read, don't keep. */
export interface UpdateContext {
  /** This stage's view of the analysis: levels already carry the person's intensity and calmed flashing. */
  frame: AnalysisFrame;
  /** Visual seconds since the last frame (0 while standing still, 0.1 at most). Use it, not a clock. */
  dt: number;
  /** Real seconds since the last frame, also while the picture stands still: for text and covers that come and go. */
  wall: number;
  /** Visual seconds since the preset started: slower with reduced motion, still after a pause. */
  time: number;
  /** Since this stage's last frame. Use these, not `frame.beat`: a stage may draw less often than the analysis runs. */
  beat: boolean;
  onset: boolean;
  palette: PaletteState;
  camera: ParamReader<typeof CAMERA_PARAMS>;
  /** The scene's camera, moved for this frame: in scenes with a layer of the group "3d", in every backend. */
  space?: Space;
  size: Size;
  /** May change at any time (the person, or the adaptive scaler). */
  quality: QualitySettings;
  media: StageMedia;
  pointer: Pointer;
  /** 1 normally, less with reduced motion: multiply shaking, zooming and big movements by it. */
  motion: number;
}

export interface LayerEnv<P extends ParamList = ParamList> {
  /** This frame's values; the same object for the layer's whole life. */
  params: ParamReader<P>;
  backend: Backend;
  /** For WebGL layers; everything made through it is freed with the layer. Null in the other backends. */
  gl: GlScope | null;
  size: Size;
  quality: QualitySettings;
  media: StageMedia;
  palette: PaletteState;
  /** 0–1, different for each layer, the same every time for the same preset. */
  seed: number;
  /** Something doesn't work, but the layer can go on. Shown to the person who opened the preset. */
  report(message: string): void;
}

/**
 * A running layer. It draws with WebGL (`drawGl`) or on a 2D canvas of its own (`draw2d`; works in both backends).
 * Never: touch the DOM, fetch, keep timers, read media elements other than `media.video` as a picture, or allocate per frame.
 */
export interface LayerInstance {
  update(ctx: UpdateContext): void;
  /** Draws premultiplied sRGB into `target`, which is bound, cleared to transparent, with blending off. */
  drawGl?(target: RenderTarget): void;
  /** Draws on a cleared canvas of `size`. */
  draw2d?(ctx: CanvasRenderingContext2D, size: Size): void;
  /** Set in `update`: false = the 2D canvas still shows the right picture, so nothing is drawn or uploaded. */
  dirty?: boolean;
  /** For `drawGl`: a part of the picture's resolution (0.25–1), a depth buffer, multisampling. Read every frame. */
  target?: { scale?: number; depth?: boolean; samples?: number };
  /** The picture's size changed. Keep what a simulation has built up. */
  resize?(size: Size): void;
  /** Asked now and then while playback is paused and nothing is drawn: true = draw me again (a clock). */
  outdated?(): boolean;
  dispose(): void;
}

export interface LayerModule {
  create(env: LayerEnv): LayerInstance | Promise<LayerInstance>;
}

export interface EffectEnv<P extends ParamList = ParamList> {
  params: ParamReader<P>;
  backend: Backend;
  gl: GlScope | null;
  size: Size;
  quality: QualitySettings;
  /** Applied to one layer (with transparency around it) instead of the whole picture. */
  onLayer: boolean;
}

/** A pass over a finished picture. */
export interface EffectInstance {
  update?(ctx: UpdateContext): void;
  /** False: nothing to do this frame (amount 0), the pass is skipped. */
  active?: boolean;
  /** Reads `input`, writes every pixel of `output` (bound, blending off). Premultiplied in, premultiplied out. */
  drawGl?(input: GlTexture, output: RenderTarget): void;
  /** Draws `source` with the effect onto a cleared canvas of the same size. */
  draw2d?(ctx: CanvasRenderingContext2D, source: HTMLCanvasElement, size: Size): void;
  resize?(size: Size): void;
  dispose(): void;
}

export interface EffectModule {
  create(env: EffectEnv): EffectInstance | Promise<EffectInstance>;
}

/** How one picture becomes another: a shader for WebGL, drawing for Canvas 2D. */
export interface TransitionModule {
  /**
   * GLSL that defines `vec4 transition(vec2 uv, float t)`, with `from(uv)`, `to(uv)` (premultiplied), the standard
   * uniforms and helpers. At t = 0 it must equal `from`, at t = 1 `to`.
   */
  fragment: string;
  /** `t` is eased already. Leaves the context as it found it (transform, alpha, operation). */
  draw2d(ctx: CanvasRenderingContext2D, from: HTMLCanvasElement, to: HTMLCanvasElement, t: number, size: Size, scene: TransitionScene): void;
}

/** What a transition in Canvas 2D may use besides the two pictures (in WebGL: the standard uniforms of the next preset). */
export interface TransitionScene {
  /** The next preset's colors. */
  palette: PaletteState;
  artwork: StageMedia["artwork"];
  /** 0–1, another one for every change. */
  seed: number;
}

/** Something about the picture that the person should know. */
export interface StageProblem {
  code: "layer_left_out" | "effect_left_out" | "layer_failed" | "effect_failed" | "shader" | "report";
  /** "layers.<id>", "effects.<n>" */
  path: string;
  message: string;
  /** Compiler messages by line of the person's code, for "shader". */
  lines?: { line: number; message: string }[];
}

/** Where a flat thing lies in space: picture units (1 = half the picture's height), z toward the viewer, degrees. */
/** Where a flat thing (text, a cover) stands in space. */
export interface PlaneAt {
  /** Its middle, in halves of the picture's height from the center: x to the right, y up, z towards the viewer. */
  x: number;
  y: number;
  z: number;
  /** Degrees: around the plane's own y axis, then x (+ brings its top toward the viewer), after z (turned like a wheel). */
  yaw: number;
  pitch: number;
  roll: number;
  scale: number;
}

/** The camera of a scene with 3D layers (`render/gl3d/camera.ts`). Its arrays are rewritten every frame: read, don't keep. */
export interface Space {
  /**
   * Column-major 4×4 from a plane's own units to clip space. At z = 0 without angles it is exactly as large as in 2D,
   * whatever the field of view. It follows the camera's small turns (sway, shake, pointer, bank), not its orbit or
   * flight, so text on it stays readable.
   */
  plane(out: Float32Array, at: PlaneAt): Float32Array;
  /** World → camera, camera → clip, both together. World: y up, units of the camera's distance / 6. */
  readonly view: Float32Array;
  readonly projection: Float32Array;
  readonly viewProjection: Float32Array;
  readonly eye: Float32Array;
  readonly forward: Float32Array;
  /** Vertical, degrees: the scene's on wide pictures, wider on tall ones (the scene's is that of the shorter side). */
  readonly fov: number;
  /** World units flown since the start; never jumps. */
  readonly travel: number;
}
