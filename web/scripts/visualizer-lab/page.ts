/**
 * The lab's page: a stage on a clock that the script moves by hand, so the same second always gives the same picture.
 * Bundled and opened by lab.mjs; not part of the app.
 */
import { AnalysisHub } from "@/lib/visualizer/analysis/hub";
import { DEMO_BPM, DEMO_SECONDS, demoPcm } from "@/lib/visualizer/analysis/sources/demo";
import { createPcmSource, type Pcm } from "@/lib/visualizer/analysis/sources/pcm";
import { createStoredSource } from "@/lib/visualizer/analysis/sources/stored";
import type { AnalysisSource } from "@/lib/visualizer/analysis/sources/types";
import { clicks, ManualClock, MATERIAL, silence, storedOf, sweep } from "@/lib/visualizer/analysis/testing";
import { BUILTIN, loadBuiltin } from "@/lib/visualizer/presets/index";
import type { ProfileId } from "@/lib/visualizer/render/quality";
import { cellsOf, DEFAULT_SAFETY, FlashLimiter, SUB_H, SUB_W, type SafetySettings } from "@/lib/visualizer/render/safety";
import { Stage, type StageEnv } from "@/lib/visualizer/render/stage";
import { Ticker, windowTicker } from "@/lib/visualizer/render/ticker";
import type { StageMedia } from "@/lib/visualizer/render/types";
import { Watchdog } from "@/lib/visualizer/render/watchdog";
import { DEFAULT_PALETTE, type PaletteInputs } from "@/lib/visualizer/scene/palette";
import type { ParamValue } from "@/lib/visualizer/scene/schema";
import type { Backend } from "@/lib/visualizer/scene/types";

interface Open {
  /** A built-in id, or a document. */
  preset: unknown;
  backend: Backend | "auto";
  signal: string;
  /** The signal as the server's analysis of a file: 16 bands, no waveform, one channel. */
  stored?: boolean;
  profile: ProfileId;
  safety?: Partial<SafetySettings>;
  transparent?: boolean;
  cover?: CoverId;
  /** What there is to read: "words" (default), "lines", "plain", "rtl", "cjk", "gaps", "estimated", "none". */
  lyrics?: string;
  /** With a moving picture as the song's video. */
  video?: boolean;
  /** Colors from there instead of the preset's: "artwork", "theme", "genre" … */
  palette?: string;
  /** Playback position to start at. */
  from?: number;
  /** "layers.sky.params.height" → value, set after the start. */
  set?: Record<string, ParamValue>;
  /** Real time with the browser's own frames, for measuring. */
  live?: boolean;
  /** Seen by others (a display): the limiter stays on. */
  shared?: boolean;
}

type CoverId = "sunset" | "light" | "dark" | "none";

/** Sky from top to bottom, the disc in it, the hills from back to front, and the colors a page would work out from it. */
const COVERS: Record<Exclude<CoverId, "none">, { sky: string[]; disc: string; hills: string[]; colors: string[] }> = {
  sunset: { sky: ["#14213d", "#7a2e62", "#e4572e", "#ffc857"], disc: "#ffe8c2", hills: ["#5b2a5e", "#33204f", "#161233"], colors: ["#e4572e", "#ffc857", "#7a2e62", "#33204f"] },
  light: { sky: ["#fdfcf8", "#f4efe4", "#f7dfd2", "#fbeee6"], disc: "#ffffff", hills: ["#e6ddd0", "#d9d3cb", "#cfd8dc"], colors: ["#f4efe4", "#f7dfd2", "#cfd8dc", "#e6ddd0"] },
  dark: { sky: ["#050507", "#0a0a10", "#101019", "#15131c"], disc: "#1f1d2b", hills: ["#0d0c14", "#09080e", "#040406"], colors: ["#101019", "#1f1d2b", "#0a0a10"] },
};

/** Made up here, so pictures with a cover, a title or lyrics have something to show. Never leaves the lab. */
function sampleCover(id: Exclude<CoverId, "none">): HTMLCanvasElement {
  const { sky, disc, hills } = COVERS[id];
  const canvas = Object.assign(document.createElement("canvas"), { width: 1000, height: 1000 });
  const ctx = canvas.getContext("2d")!;
  const fill = ctx.createLinearGradient(0, 0, 300, 1000);
  [0, 0.45, 0.75, 1].forEach((at, i) => fill.addColorStop(at, sky[i]));
  ctx.fillStyle = fill;
  ctx.fillRect(0, 0, 1000, 1000);
  ctx.fillStyle = disc;
  ctx.beginPath();
  ctx.arc(640, 420, 170, 0, Math.PI * 2);
  ctx.fill();
  hills.forEach((color, i) => {
    const height = [640, 740, 850][i];
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(0, 1000);
    for (let x = 0; x <= 1000; x += 10) ctx.lineTo(x, height + 60 * Math.sin(x / 130 + height) + 25 * Math.sin(x / 41 + height * 2));
    ctx.lineTo(1000, 1000);
    ctx.fill();
  });
  return canvas;
}

/** Lines written for the lab: nobody's song. */
const TEXTS: Record<string, string[]> = {
  latin: [
    "Slow light is falling on the harbor",
    "every window keeps a little of the sun",
    "I count the boats until they're only colors",
    "and I hum along",
    "Hold on to the evening, hold on to the sound",
    "we could stay until the last lamp's going down and nobody is left around",
    "Oh",
    "the water knows the way",
  ],
  rtl: ["אור איטי נופל על הנמל", "כל חלון שומר מעט מן השמש", "أعدّ القوارب حتى تصير ألوانا", "ונשארים עד שהערב Sonara נרדם"],
  cjk: ["ゆっくりと光が港に落ちていく", "窓はどれも少しだけ太陽を覚えている、ずっと。", "我数着船只，直到它们只剩下颜色", "저녁을 붙잡고 소리를 붙잡아"],
};

function sampleLyrics(kind: string): StageMedia["lyrics"] {
  if (kind === "none") return null;
  const texts = TEXTS[kind] ?? TEXTS.latin;
  if (kind === "plain") return { synced: false, lines: [], plain: [...texts, "", ...texts.map((t) => t), "", ...texts].join("\n"), offsetMs: 0, credit: "Lyrics: Sonara lab" };
  const lines = Array.from({ length: 24 }, (_, i) => {
    const text = texts[i % texts.length];
    // "gaps": ten quiet seconds after every fourth line.
    const start = 1000 + i * 2600 + (kind === "gaps" ? Math.floor(i / 4) * 10_000 : 0);
    const parts = kind === "cjk" ? [...text] : text.split(/(?<= )/);
    const letters = parts.reduce((sum, p) => sum + p.length, 0);
    let at = start;
    const words = parts.map((part) => {
      const from = at;
      at += (2200 * part.length) / letters;
      return { start_ms: from, end_ms: at - 20, text: part };
    });
    return { start_ms: start, end_ms: start + 2300, text, words: kind === "lines" ? null : words, estimated: kind === "estimated" };
  });
  return { synced: true, lines, plain: null, offsetMs: 0, credit: "Lyrics: Sonara lab" };
}

/** A video from a canvas: the lab's own, so nothing has to be loaded. */
async function sampleVideo(): Promise<HTMLVideoElement> {
  const canvas = Object.assign(document.createElement("canvas"), { width: 960, height: 540 });
  const ctx = canvas.getContext("2d")!;
  const paint = () => {
    const t = clock.time;
    const sky = ctx.createLinearGradient(0, 0, 0, 540);
    sky.addColorStop(0, "#0b2a4a");
    sky.addColorStop(0.55, "#c2543a");
    sky.addColorStop(0.56, "#1c3d4d");
    sky.addColorStop(1, "#071521");
    ctx.fillStyle = sky;
    ctx.fillRect(0, 0, 960, 540);
    ctx.fillStyle = "#ffd9a0";
    ctx.beginPath();
    ctx.arc(480 + 260 * Math.sin(t * 0.2), 250, 60, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#0a0f18";
    for (let i = 0; i < 9; i += 1) ctx.fillRect(((i * 137 + t * 30) % 1100) - 90, 300 - (i % 4) * 34, 62, 300);
    setTimeout(paint, 33);
  };
  paint();
  const video = Object.assign(document.createElement("video"), { muted: true, playsInline: true, srcObject: canvas.captureStream(30) });
  await video.play();
  await new Promise((done) => setTimeout(done, 200));
  return video;
}

const FAMILY = "system-ui, sans-serif";

function sampleMedia(cover: CoverId, lyrics = "words", number = 1): Partial<StageMedia> {
  const artwork = cover === "none" ? null : sampleCover(cover);
  return {
    track:
      number === 1
        ? { id: "lab", title: "Sample song", artist: "Sonara lab", album: "Test pictures", durationS: 64, year: 2026, genre: "Electronic" }
        : { id: `lab-${number}`, title: "A second song with a longer name", artist: "Sonara lab & friends", album: "More test pictures", durationS: 64, year: 2024, genre: "Jazz" },
    next: number === 1 ? { title: "A second song with a longer name", artist: "Sonara lab & friends" } : null,
    artwork,
    artworkUrl: artwork?.toDataURL("image/jpeg", 0.8) ?? null,
    lyrics: sampleLyrics(lyrics),
    fonts: { display: FAMILY, body: FAMILY },
    // Whatever image a preset asks for.
    image: () => createImageBitmap(sampleCover("sunset")),
  };
}

/** What a page knows about colors; each source gives other ones, so `--palette` shows a difference. */
function sampleColors(cover: CoverId): PaletteInputs {
  return {
    artwork: cover === "none" ? null : COVERS[cover].colors,
    playlist: ["#2a9d8f", "#e9c46a", "#f4a261"],
    genre: ["#00b4d8", "#90e0ef", "#7209b7"],
    theme: { colors: ["#7c5cff", "#22c55e", "#f59e0b"], background: "#0b0b12", text: "#f5f5fa" },
    seed: "lab",
    hour: 21,
  };
}

const gridOf = (bpm: number) => Array.from({ length: Math.floor((DEMO_SECONDS * bpm) / 60) }, (_, i) => (i * 60) / bpm);

/** Sound to look at, with its beats where they're known. */
async function soundOf(signal: string): Promise<{ pcm: Pcm; beats?: number[]; bpm?: number | null }> {
  if (signal === "demo") return { pcm: demoPcm, beats: gridOf(DEMO_BPM), bpm: DEMO_BPM };
  if (signal === "silence") return { pcm: silence() };
  if (signal === "sweep") return { pcm: sweep() };
  if (signal === "clicks") return { pcm: clicks(128), beats: gridOf(128), bpm: 128 };
  if (signal in MATERIAL) return MATERIAL[signal](DEMO_SECONDS);
  const response = await fetch(signal);
  const decoded = await new OfflineAudioContext(2, 1, 44_100).decodeAudioData(await response.arrayBuffer());
  const left = decoded.getChannelData(0);
  const right = decoded.numberOfChannels > 1 ? decoded.getChannelData(1) : left;
  const pcm: Pcm = {
    sampleRate: decoded.sampleRate,
    render(from, count, l, r, at) {
      for (let i = 0; i < count; i += 1) {
        l[at + i] = left[from + i] ?? 0;
        r[at + i] = right[from + i] ?? 0;
      }
    },
  };
  return { pcm };
}

/** "nothing": music plays, and there is no analysis of it. */
async function sourcesOf(signal: string, stored: boolean): Promise<AnalysisSource[]> {
  if (signal === "nothing") return [];
  const sound = await soundOf(signal);
  if (!stored) return [createPcmSource(sound.pcm, "simulated", "live")];
  const source = createStoredSource();
  source.setAnalysis("track", storedOf(sound.pcm, DEMO_SECONDS, sound));
  return [source];
}

/** Counts what WebGL really has, not what the engine believes. */
const objects = { made: 0, freed: 0 };
for (const kind of ["Texture", "Buffer", "Framebuffer", "Renderbuffer", "VertexArray", "Program", "Shader", "Sampler", "Query"]) {
  const proto = WebGL2RenderingContext.prototype as unknown as Record<string, (...args: unknown[]) => unknown>;
  const create = proto[`create${kind}`];
  const free = proto[`delete${kind}`];
  proto[`create${kind}`] = function (this: unknown, ...args) {
    objects.made += 1;
    return create.apply(this, args);
  };
  proto[`delete${kind}`] = function (this: unknown, ...args) {
    if (args[0]) objects.freed += 1;
    return free.apply(this, args);
  };
}

let now = 1000;
let queue: ((now: number) => void)[] = [];
const byHand = new Ticker({
  request: (callback) => queue.push(callback),
  cancel: () => void (queue = []),
  later: () => 0,
  clear: () => undefined,
  now: () => now,
  hidden: () => false,
  onVisibility: () => () => undefined,
});

let stage: Stage | null = null;
let recording: MediaStream | null = null;
let clock = new ManualClock();
let started = 0;

const box = document.getElementById("stage")!;

const lab = {
  presets: BUILTIN.map((entry) => entry.id),
  signals: ["demo", "silence", "nothing", "sweep", "clicks", ...Object.keys(MATERIAL)],

  async open(options: Open) {
    lab.close();
    clock = new ManualClock();
    clock.length = 64;
    clock.time = options.from ?? 0;
    if (options.live) {
      started = performance.now() - clock.time * 1000;
      clock.position = () => (performance.now() - started) / 1000;
    }
    const hub = new AnalysisHub({ clock, sources: await sourcesOf(options.signal, options.stored === true) });
    const env: Partial<StageEnv> = {
      ticker: options.live ? windowTicker() : byHand,
      watchdog: new Watchdog({ get: () => null, set: () => undefined, remove: () => undefined, keys: () => [] }),
      pixelRatio: () => 1,
    };
    const problems: string[] = [];
    stage = new Stage(box, {
      hub,
      env,
      quality: options.profile,
      adaptive: false,
      backend: options.backend,
      transparent: options.transparent,
      shared: options.shared,
      safety: { ...DEFAULT_SAFETY, ...options.safety },
      media: { ...sampleMedia(options.cover ?? "sunset", options.lyrics), video: options.video ? await sampleVideo() : null },
      palette: options.palette ? { ...DEFAULT_PALETTE, source: options.palette } : null,
      paletteInputs: sampleColors(options.cover ?? "sunset"),
      onStatus: (status) => {
        if (status.reason) problems.push(status.reason);
      },
    });
    const preset = typeof options.preset === "string" ? await loadBuiltin(options.preset) : options.preset;
    if (!preset) throw new Error(`There is no preset "${String(options.preset)}". There are: ${lab.presets.join(", ")}`);
    const begin = performance.now();
    const result = await stage.show(preset, { ref: "lab", deliberate: true });
    const ms = Math.round(performance.now() - begin);
    for (const [path, value] of Object.entries(options.set ?? {})) if (!stage.set(path, value)) problems.push(`Nothing at ${path}`);
    return { ...result, startMs: ms, backend: stage.status.backend, problems: [...result.problems, ...problems] };
  },

  /** Moves the clock and draws every frame on the way. */
  async advance(seconds: number, fps: number) {
    const frames = Math.max(1, Math.round(seconds * fps));
    for (let i = 0; i < frames; i += 1) {
      now += 1000 / fps;
      clock.time += 1 / fps;
      const callbacks = queue;
      queue = [];
      for (const callback of callbacks) callback(now);
      // Lets promises and the watcher of the size have a turn.
      if (i % 30 === 29) await new Promise((done) => setTimeout(done, 0));
    }
    return { time: clock.time, status: stage?.status, stats: stage?.stats() };
  },

  async change(preset: unknown, transition: { type: string; duration: number } | undefined) {
    const doc = typeof preset === "string" ? await loadBuiltin(preset) : preset;
    return stage!.show(doc, { transition });
  },
  set: (path: string, value: ParamValue) => stage!.set(path, value),
  /** The next song begins: another title, cover and colors. */
  song(cover: CoverId) {
    stage!.setPaletteInputs(sampleColors(cover));
    stage!.setMedia(sampleMedia(cover, undefined, 2));
  },
  /** How much of the picture the WebGL limiter holds back now, 0–1. */
  held: () => (stage as unknown as { compositor?: { held?(): number } } | null)?.compositor?.held?.() ?? 0,
  /** Records the canvas as a stream, or stops: what a clip would get. True when the browser could. */
  record(on: boolean) {
    for (const track of recording?.getTracks() ?? []) track.stop();
    recording = on ? (stage?.stream(30) ?? null) : null;
    return recording !== null;
  },
  pause: (paused: boolean) => void (clock.isPlaying = !paused),
  stats: () => stage?.stats(),
  status: () => stage?.status,

  /** Milliseconds of the main thread per frame. */
  async cost(frames: number, fps: number) {
    let ms = 0;
    let worst = 0;
    let worstAt = 0;
    for (let i = 0; i < frames; i += 1) {
      now += 1000 / fps;
      clock.time += 1 / fps;
      const callbacks = queue;
      queue = [];
      const begin = performance.now();
      for (const callback of callbacks) callback(now);
      const took = performance.now() - begin;
      ms += took;
      if (took > worst) [worst, worstAt] = [took, clock.time];
      if (i % 20 === 19) await new Promise((done) => setTimeout(done, 0));
    }
    return { msPerFrame: ms / frames, worstMs: worst, worstAt };
  },

  /** Real frames for some seconds: rate, main thread, graphics card. */
  async run(seconds: number) {
    await new Promise((done) => setTimeout(done, seconds * 1000));
    return stage!.stats();
  },

  /**
   * How often the picture would flash without the limiter: the same measurement as the limiter's, on the finished
   * picture. "hot" is the share of the time in which it would step in.
   */
  async flashes(seconds: number) {
    // The limiter's own parts, every pixel in them: halved while more than twice as large, then scaled once (as the
    // Canvas 2D way of drawing does; one drawImage straight down skips pixels and sees thin lines flicker).
    const small = Object.assign(document.createElement("canvas"), { width: SUB_W, height: SUB_H });
    const ctx = small.getContext("2d", { willReadFrequently: true })!;
    ctx.imageSmoothingQuality = "medium";
    const halves: HTMLCanvasElement[] = [];
    const shrink = (source: HTMLCanvasElement) => {
      let from = source;
      let { width, height } = source;
      for (let n = 0; width > SUB_W * 2 || height > SUB_H * 2; n += 1) {
        width = Math.max(SUB_W, Math.ceil(width / 2));
        height = Math.max(SUB_H, Math.ceil(height / 2));
        halves[n] ??= document.createElement("canvas");
        const step = halves[n];
        step.width = width;
        step.height = height;
        step.getContext("2d")!.drawImage(from, 0, 0, width, height);
        from = step;
      }
      ctx.globalCompositeOperation = "copy";
      ctx.drawImage(from, 0, 0, SUB_W, SUB_H);
    };
    const limiter = new FlashLimiter();
    const cells = new Float32Array(SUB_W * SUB_H * 3);
    let hot = 0;
    const fps = 30;
    const frames = seconds * fps;
    for (let i = 0; i < frames; i += 1) {
      now += 1000 / fps;
      clock.time += 1 / fps;
      const callbacks = queue;
      queue = [];
      for (const callback of callbacks) callback(now);
      const canvas = stage!.element;
      if (!(canvas instanceof HTMLCanvasElement)) return { hot: 0 };
      shrink(canvas);
      limiter.step(cellsOf(ctx.getImageData(0, 0, SUB_W, SUB_H).data, cells), 1 / fps, "standard");
      if (limiter.active) hot += 1;
      if (i % 30 === 29) await new Promise((done) => setTimeout(done, 0));
    }
    return { hot: hot / frames };
  },

  /** The picture on the canvas, smaller, as a WebP address. */
  webp(width: number, height: number, quality: number): string {
    const canvas = stage!.element as HTMLCanvasElement;
    const out = Object.assign(document.createElement("canvas"), { width, height });
    const ctx = out.getContext("2d")!;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(canvas, 0, 0, width, height);
    return out.toDataURL("image/webp", quality);
  },
  /** One more frame and its picture, before the browser clears the canvas. */
  async frameAsWebp(width: number, height: number, quality: number) {
    now += 1000 / 60;
    const callbacks = queue;
    queue = [];
    for (const callback of callbacks) callback(now);
    return lab.webp(width, height, quality);
  },
  /** What the app's "save picture" gives, as a data address. */
  async capture(width: number, height: number, transparent: boolean): Promise<string> {
    const blob = await stage!.capture({ width, height, transparent });
    return new Promise((done) => {
      const reader = new FileReader();
      reader.onload = () => done(reader.result as string);
      reader.readAsDataURL(blob);
    });
  },

  close() {
    lab.record(false);
    const before = objects.made - objects.freed;
    const live = stage?.stats().objects ?? 0;
    const gl = (stage as unknown as { compositor?: { gl?: { live: number } | null } } | null)?.compositor?.gl ?? null;
    stage?.dispose();
    stage = null;
    queue = [];
    return { live, left: gl?.live ?? 0, made: objects.made, before, after: objects.made - objects.freed };
  },
};

declare global {
  interface Window {
    lab: typeof lab;
  }
}
window.lab = lab;
document.documentElement.dataset.ready = "";
