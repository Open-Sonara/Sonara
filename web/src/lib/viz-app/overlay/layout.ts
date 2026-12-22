/**
 * Sonara Visualizer (Phase 44): how an overlay's parts are laid out and look, the same on the overlay's page and in the
 * builder's preview. Places and sizes are percent of the page (server `services/visualizer/overlays.py`, `Element`).
 * Not desktop-synced; no `next/*` imports.
 */
import type { LyricsLine } from "@/lib/api/types";
import { activeLineIndex } from "@/lib/player/lyrics";
import type { ElementKind, ElementStyle, OverlayElement, OverlayLyrics, OverlayOptions } from "../displays/types";

export const MAX_ELEMENTS = 12;

export const FONT_STACKS: Record<OverlayOptions["font"], string> = {
  system: 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif',
  serif: 'Georgia, "Times New Roman", serif',
  rounded: 'ui-rounded, "SF Pro Rounded", "Nunito", "Varela Round", system-ui, sans-serif',
  mono: 'ui-monospace, "SFMono-Regular", Consolas, "Liberation Mono", monospace',
};

export const ELEMENT_WORDS: Record<ElementKind, { label: string; help: string }> = {
  visual: { label: "Picture", help: "The preset, moving with the music." },
  track: { label: "Title and artist", help: "What plays, as far as you let it be shown." },
  artwork: { label: "Cover", help: "The cover of what plays." },
  progress: { label: "Progress", help: "How far the song is." },
  spectrum: { label: "Spectrum", help: "Bars of the sound’s bands, without the waveform." },
  lyrics: { label: "Lyrics", help: "The line being sung, when lyrics may be shown." },
};

/** Sizes streaming software is usually set to. */
export const SIZE_PRESETS: readonly { label: string; width: number; height: number }[] = [
  { label: "1080p (1920 × 1080)", width: 1920, height: 1080 },
  { label: "720p (1280 × 720)", width: 1280, height: 720 },
  { label: "1440p (2560 × 1440)", width: 2560, height: 1440 },
  { label: "4K (3840 × 2160)", width: 3840, height: 2160 },
  { label: "Upright (1080 × 1920)", width: 1080, height: 1920 },
];

export const DEFAULT_STYLE: ElementStyle = { align: "left", size: 1, color: null, background: null, background_opacity: 0, radius: 0, animation: "fade", lyrics: "line" };

/** Where a new part goes first. */
const PLACES: Record<ElementKind, Pick<OverlayElement, "x" | "y" | "width" | "height">> = {
  visual: { x: 0, y: 0, width: 100, height: 100 },
  track: { x: 15, y: 82, width: 50, height: 12 },
  artwork: { x: 3, y: 78, width: 10.5, height: 18.7 },
  progress: { x: 15, y: 95, width: 50, height: 1.2 },
  spectrum: { x: 70, y: 80, width: 27, height: 16 },
  lyrics: { x: 10, y: 60, width: 80, height: 14 },
};

/** A new part of this kind with an id nobody has. */
export function newElement(kind: ElementKind, taken: readonly Pick<OverlayElement, "id">[]): OverlayElement {
  let id: string = kind;
  for (let n = 2; taken.some((e) => e.id === id); n += 1) id = `${kind}-${n}`;
  return { id, kind, ...PLACES[kind], opacity: 1, visible: true, style: { ...DEFAULT_STYLE, align: kind === "lyrics" ? "center" : "left" } };
}

const clamp = (x: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, Number.isFinite(x) ? x : lo));
const round = (x: number) => Math.round(x * 10) / 10;

/** A place and size that stay on the page (the server's limits). */
export function placed(element: OverlayElement, change: Partial<Pick<OverlayElement, "x" | "y" | "width" | "height">>): OverlayElement {
  const width = round(clamp(change.width ?? element.width, 1, 100));
  const height = round(clamp(change.height ?? element.height, 1, 100));
  return {
    ...element,
    width,
    height,
    x: round(clamp(change.x ?? element.x, 0, 100 - width)),
    y: round(clamp(change.y ?? element.y, 0, 100 - height)),
  };
}

/** A color with an opacity, for a background. */
export function withOpacity(hex: string | null, opacity: number): string | undefined {
  if (!hex || !/^#[0-9a-f]{6}$/i.test(hex) || opacity <= 0) return undefined;
  const n = Number.parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${Math.min(1, opacity)})`;
}

function luminance(hex: string): number {
  const n = Number.parseInt(hex.slice(1), 16);
  const channel = (c: number) => {
    const v = c / 255;
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel((n >> 16) & 255) + 0.7152 * channel((n >> 8) & 255) + 0.0722 * channel(n & 255);
}

/** The text's color: the element's own, else the palette's lightest (on a dark or see-through ground) or darkest. */
export function textColor(style: Pick<ElementStyle, "color" | "background" | "background_opacity">, colors: readonly string[]): string {
  if (style.color) return style.color;
  const valid = colors.filter((c) => /^#[0-9a-f]{6}$/i.test(c));
  const light = style.background && style.background_opacity >= 0.5 && luminance(style.background) > 0.5;
  if (!valid.length) return light ? "#111111" : "#ffffff";
  const sorted = [...valid].sort((a, b) => luminance(a) - luminance(b));
  const pick = light ? sorted[0] : sorted[sorted.length - 1];
  // A color too close to the ground is no use: plain white or black then.
  return light ? (luminance(pick) < 0.2 ? pick : "#111111") : luminance(pick) > 0.45 ? pick : "#ffffff";
}

/** The lines around the one being sung: before, now, after (for "line", "words" and "scroll"). */
export function lyricsAt(lyrics: Pick<OverlayLyrics, "synced" | "lines" | "offset_ms"> | null, positionMs: number): { index: number; previous: LyricsLine | null; current: LyricsLine | null; next: LyricsLine | null } {
  if (!lyrics || !lyrics.synced || !lyrics.lines.length) return { index: -1, previous: null, current: null, next: null };
  const index = activeLineIndex(lyrics.lines, positionMs, lyrics.offset_ms);
  const at = (i: number) => (i >= 0 && i < lyrics.lines.length ? lyrics.lines[i] : null);
  return { index, previous: at(index - 1), current: at(index), next: at(index + 1) };
}

/** How far the song is, 0–1. */
export function progressOf(position: number, duration: number): number {
  return duration > 0 ? clamp(position / duration, 0, 1) : 0;
}

/** Whether anything of the track is shown at all (else the page may be blank with `when_idle: hide`). */
export function showsTrack(options: Pick<OverlayOptions, "elements">): boolean {
  return options.elements.some((e) => e.visible && e.kind !== "visual");
}
