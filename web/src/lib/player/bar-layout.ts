import { codecName } from "@/lib/library/track-mapping";

/**
 * The player bar's right-hand controls, grouped [video?, Now playing, Lyrics, Queue] · [Devices] · [Volume] ·
 * [Full screen, More]. When the space for them is too narrow, the less-used ones move into "More" in a fixed order,
 * so nothing is clipped or wraps. Widths match the markup: 32 px buttons, 4 px gaps inside a group, 10 px between
 * groups, a 72 px volume slider.
 */

export type CollapsibleControl = "fullscreen" | "devices" | "volume-slider" | "now-playing" | "video";

export const BAR_BUTTON = 32;
export const BAR_GAP = 4;
export const BAR_GROUP_GAP = 10;
export const BAR_SLIDER = 72;

/** What leaves the row first. Lyrics, Queue, the mute button and "More" always stay. */
export const COLLAPSE_ORDER: readonly CollapsibleControl[] = ["fullscreen", "devices", "volume-slider", "now-playing", "video"];

/** The width the controls need with some of them in "More". */
export function controlsWidth(collapsed: ReadonlySet<CollapsibleControl>, { video, devices }: { video: boolean; devices: boolean }): number {
  const group = (buttons: number, extra = 0) => (buttons > 0 ? buttons * BAR_BUTTON + (buttons - 1) * BAR_GAP + extra : 0);
  const panels = 2 + (collapsed.has("now-playing") ? 0 : 1) + (video && !collapsed.has("video") ? 1 : 0);
  const groups = [
    group(panels),
    devices && !collapsed.has("devices") ? group(1) : 0,
    group(1, collapsed.has("volume-slider") ? 0 : BAR_GAP + BAR_SLIDER),
    group(collapsed.has("fullscreen") ? 1 : 2),
  ].filter((w) => w > 0);
  return groups.reduce((sum, w) => sum + w, 0) + (groups.length - 1) * BAR_GROUP_GAP;
}

/**
 * Which controls go into "More" for the available width (unknown width: none). `video` and `devices`: whether
 * those buttons exist at all (a track with a music video; Sonara Connect switched on).
 */
export function collapsedControls(width: number, options: { video: boolean; devices: boolean }): Set<CollapsibleControl> {
  const collapsed = new Set<CollapsibleControl>();
  if (!Number.isFinite(width) || width <= 0) return collapsed;
  for (const control of COLLAPSE_ORDER) {
    if (controlsWidth(collapsed, options) <= width) break;
    if (control === "video" && !options.video) continue;
    if (control === "devices" && !options.devices) continue;
    collapsed.add(control);
  }
  return collapsed;
}

/** A short, never-truncated quality label: "FLAC 16/44.1", "FLAC 44.1", "MP3 320", "Opus 160". */
export function qualityShort(info: { codec: string; bitrate_kbps: number | null; lossless: boolean; sample_rate_hz: number | null; transcoded: boolean; bit_depth?: number | null }): string {
  const name = codecName(info.codec);
  const khz = info.sample_rate_hz ? String(Math.round(info.sample_rate_hz / 100) / 10) : null;
  if (info.lossless && !info.transcoded) {
    if (info.bit_depth && khz) return `${name} ${info.bit_depth}/${khz}`;
    return khz ? `${name} ${khz}` : name;
  }
  return info.bitrate_kbps ? `${name} ${Math.round(info.bitrate_kbps)}` : name;
}

/** Whether a lossless stream counts as hi-res (more than 16 bits or more than 48 kHz). */
export function isHiRes(info: { lossless: boolean; transcoded: boolean; sample_rate_hz: number | null; bit_depth?: number | null }): boolean {
  return info.lossless && !info.transcoded && ((info.bit_depth ?? 0) > 16 || (info.sample_rate_hz ?? 0) > 48_000);
}
