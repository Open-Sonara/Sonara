/**
 * Sonara Visualizer (Phase 44): what a picture or a clip of the visualizer can be (§59.43): sizes (the screen, wallpapers
 * for phones, tablets and screens, one's own up to 8K), the video formats this browser really records (asked with
 * `MediaRecorder.isTypeSupported`, research §7.4: MP4 in Chrome and Safari, WebM in Firefox, transparency only with VP8 or
 * VP9 in Chromium), and how much memory a clip would take. Pure: the browser comes in as arguments.
 * Not desktop-synced; no `next/*` imports.
 */

/** The engine's limit for pictures (`render/capture.ts`). */
export const MAX_PICTURE = 8192;
/** Clips: 4K at most, and at most a minute. */
export const MAX_CLIP_SIDE = 3840;
export const MAX_CLIP_SECONDS = 60;
export const CLIP_LENGTHS = [5, 10, 15, 30, 60] as const;
export const CLIP_RATES = [24, 30, 60] as const;
/** How much detail a clip keeps: bits per pixel and frame. Smaller files lose fine detail in fast movement first. */
export const CLIP_QUALITIES = [
  { id: "small", label: "Smaller file", bits: 0.05 },
  { id: "standard", label: "Standard", bits: 0.1 },
  { id: "high", label: "High", bits: 0.2 },
] as const;
export type ClipQuality = (typeof CLIP_QUALITIES)[number]["id"];
const MIN_SIDE = 16;

export interface SizeChoice {
  id: string;
  label: string;
  width: number;
  height: number;
}

/** Wallpapers and common screens, portrait for phones and tablets. */
export const PICTURE_SIZES: readonly SizeChoice[] = [
  { id: "phone", label: "Phone wallpaper", width: 1170, height: 2532 },
  { id: "phone-large", label: "Large phone wallpaper", width: 1290, height: 2796 },
  { id: "tablet", label: "Tablet wallpaper", width: 2048, height: 2732 },
  { id: "full-hd", label: "Full HD", width: 1920, height: 1080 },
  { id: "qhd", label: "QHD", width: 2560, height: 1440 },
  { id: "ultrawide", label: "Ultrawide", width: 3440, height: 1440 },
  { id: "4k", label: "4K", width: 3840, height: 2160 },
  { id: "8k", label: "8K", width: 7680, height: 4320 },
  { id: "square", label: "Square", width: 2048, height: 2048 },
];

export const CLIP_SIZES: readonly SizeChoice[] = [
  { id: "720p", label: "HD", width: 1280, height: 720 },
  { id: "1080p", label: "Full HD", width: 1920, height: 1080 },
  { id: "vertical", label: "Phone, upright", width: 1080, height: 1920 },
  { id: "square", label: "Square", width: 1080, height: 1080 },
  { id: "4k", label: "4K", width: 3840, height: 2160 },
];

/** The screen in real pixels ("This screen"), even when the window is smaller. */
export function screenSize(screen: { width: number; height: number } | null | undefined, pixelRatio: number): SizeChoice | null {
  if (!screen || !(screen.width > 0) || !(screen.height > 0)) return null;
  const k = Math.max(1, Math.min(4, pixelRatio || 1));
  const width = Math.round(screen.width * k);
  const height = Math.round(screen.height * k);
  return { id: "screen", label: "This screen", ...fitSize(width, height, MAX_PICTURE) };
}

/** Within `most` on the longer side, keeping the shape; whole even pixels (video encoders want even sizes). */
export function fitSize(width: number, height: number, most: number, even = false): { width: number; height: number } {
  const w = Number.isFinite(width) && width > 0 ? width : 1920;
  const h = Number.isFinite(height) && height > 0 ? height : 1080;
  const k = Math.min(1, most / Math.max(w, h));
  const round = (v: number) => {
    const r = Math.max(MIN_SIDE, Math.round(v * k));
    return even ? r - (r % 2) : r;
  };
  return { width: Math.min(most, round(w)), height: Math.min(most, round(h)) };
}

/** A size typed by the person: null with a sentence when it can't be. */
export function ownSize(width: number, height: number, most: number): { width: number; height: number } | { error: string } {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width < MIN_SIDE || height < MIN_SIDE) return { error: `Width and height of at least ${MIN_SIDE} pixels.` };
  if (width > most || height > most) return { error: `At most ${most.toLocaleString("en-US")} pixels each way.` };
  return { width: Math.round(width), height: Math.round(height) };
}

export const sizeText = (s: { width: number; height: number }) => `${s.width.toLocaleString("en-US")} × ${s.height.toLocaleString("en-US")}`;

// --- clips ----------------------------------------------------------------------------------------------------------------

export interface ClipFormat {
  id: "mp4" | "webm-vp9" | "webm-vp8" | "webm";
  /** What is asked of MediaRecorder. */
  mime: string;
  label: string;
  extension: "mp4" | "webm";
  /** Keeps a transparent background (only VP8 and VP9 in Chromium do; others drop it without a word, R23). */
  transparent: boolean;
}

/** Video only: a clip never has sound. */
const CANDIDATES: readonly Omit<ClipFormat, "transparent">[] = [
  { id: "mp4", mime: 'video/mp4;codecs="avc1.640028"', label: "MP4 (H.264)", extension: "mp4" },
  { id: "mp4", mime: "video/mp4", label: "MP4", extension: "mp4" },
  { id: "webm-vp9", mime: 'video/webm;codecs="vp9"', label: "WebM (VP9)", extension: "webm" },
  { id: "webm-vp8", mime: 'video/webm;codecs="vp8"', label: "WebM (VP8)", extension: "webm" },
  { id: "webm", mime: "video/webm", label: "WebM", extension: "webm" },
];

export interface Recorder {
  isTypeSupported(mime: string): boolean;
}

/**
 * The formats this browser records, best first, one of each kind. `chromium`: whether transparency can be kept (only
 * Chromium's VP8 and VP9 software encoders keep alpha; research §7.4).
 */
export function clipFormats(recorder: Recorder | null | undefined, chromium: boolean): ClipFormat[] {
  if (!recorder) return [];
  const out: ClipFormat[] = [];
  for (const c of CANDIDATES) {
    if (out.some((f) => f.id === c.id || (c.id === "webm" && f.extension === "webm"))) continue;
    let ok = false;
    try {
      ok = recorder.isTypeSupported(c.mime);
    } catch {
      ok = false;
    }
    if (ok) out.push({ ...c, transparent: chromium && (c.id === "webm-vp9" || c.id === "webm-vp8") });
  }
  return out;
}

/** Whether a user agent is Chromium's (Chrome, Edge, Opera, Brave …), from its brands or its string. */
export function isChromium(nav: { userAgent?: string; userAgentData?: { brands?: { brand: string }[] } } | null | undefined): boolean {
  if (!nav) return false;
  if (nav.userAgentData?.brands?.some((b) => /chromium/i.test(b.brand))) return true;
  // Chrome on iPhone and iPad ("CriOS") is WebKit underneath, so it doesn't count.
  return /(?:Chrome|Chromium)\/\d/.test(nav.userAgent ?? "");
}

/**
 * What was really recorded (R23: a browser may pick another codec and drop transparency without an error): the format
 * from `recorder.mimeType` after `start`, and whether it still keeps transparency.
 */
export function recordedAs(mimeType: string, asked: ClipFormat): { extension: "mp4" | "webm"; transparent: boolean; changed: boolean } {
  const type = mimeType.toLowerCase();
  const extension = type.includes("mp4") ? "mp4" : type.includes("webm") || type.includes("matroska") ? "webm" : asked.extension;
  const codec = /vp0?9/.test(type) ? "vp9" : /vp0?8/.test(type) ? "vp8" : null;
  const transparent = asked.transparent && extension === "webm" && (codec !== null || asked.id === "webm-vp9" || asked.id === "webm-vp8") && !/avc|h264|av01|av1/.test(type);
  const changed = type !== "" && extension !== asked.extension;
  return { extension, transparent, changed };
}

/** Bits a second for a clip: the quality's bits per pixel and frame (0.1 for standard), within 1–60 Mbit/s. */
export function clipBitrate(width: number, height: number, fps: number, quality: ClipQuality = "standard"): number {
  const bits = CLIP_QUALITIES.find((q) => q.id === quality)?.bits ?? 0.1;
  return Math.round(Math.max(1_000_000, Math.min(60_000_000, width * height * fps * bits)));
}

/** Bytes a clip takes in memory until it is saved. */
export function clipBytes(width: number, height: number, fps: number, seconds: number, quality: ClipQuality = "standard"): number {
  return Math.round((clipBitrate(width, height, fps, quality) / 8) * seconds * 1.1);
}

/**
 * The most a clip may take on this device: a quarter of what the browser says the device has (`navigator.deviceMemory`,
 * in GB, rounded down by browsers), else 512 MB; never more than 1 GB.
 */
export function clipMemoryLimit(deviceMemoryGb: number | null | undefined): number {
  const gb = typeof deviceMemoryGb === "number" && deviceMemoryGb > 0 ? deviceMemoryGb : 2;
  return Math.min(1024, Math.max(64, gb * 256)) * 1024 * 1024;
}

export const megabytes = (bytes: number) => `${Math.max(1, Math.round(bytes / (1024 * 1024))).toLocaleString("en-US")} MB`;

/** `<song> – visualizer.<ext>`, without characters file systems refuse. */
export function captureFileName(title: string | null | undefined, extension: string, when: Date = new Date()): string {
  const base = (title ?? "")
    .replace(/[\u0000-\u001f\u007f<>:"/\\|?*]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/^\.+|\.+$/g, "")
    .slice(0, 80);
  const stamp = `${when.getFullYear()}-${String(when.getMonth() + 1).padStart(2, "0")}-${String(when.getDate()).padStart(2, "0")} ${String(when.getHours()).padStart(2, "0")}.${String(when.getMinutes()).padStart(2, "0")}.${String(when.getSeconds()).padStart(2, "0")}`;
  return `${base || "Visualizer"} ${stamp}.${extension}`;
}

/** What the picture leaves out unless the person ticks it (decisions §3: covers, lyrics and videos aren't theirs to share). */
export interface Includes {
  trackInfo: boolean;
  cover: boolean;
  lyrics: boolean;
  video: boolean;
}

/** The engine's `without` (groups or types of layers) for what isn't ticked. */
export function withoutFor(includes: Includes): string[] {
  const out: string[] = [];
  if (!includes.trackInfo) out.push("track-info");
  if (!includes.cover) out.push("artwork");
  if (!includes.lyrics) out.push("lyrics");
  if (!includes.video) out.push("video");
  return out;
}
