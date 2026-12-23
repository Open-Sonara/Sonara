import { codecName } from "@/lib/library/track-mapping";
import { deliveredLossless, hiResDelivery, type DeliveredQuality } from "@/lib/player/sound";

/**
 * The player bar's right-hand controls, grouped [video?, Now playing, Lyrics, Queue] · [Devices] · [Volume] ·
 * [Visualizer?, Full screen, More]. When the space for them is too narrow, the less-used ones move into "More" in a fixed order,
 * so nothing is clipped or wraps. Widths match the markup: 32 px buttons, 4 px gaps inside a group, 10 px between
 * groups, a 72 px volume slider.
 */

export type CollapsibleControl = "visualizer" | "fullscreen" | "devices" | "volume-slider" | "now-playing" | "video";

export const BAR_BUTTON = 32;
export const BAR_GAP = 4;
export const BAR_GROUP_GAP = 10;
export const BAR_SLIDER = 72;

/**
 * What leaves the row first. Lyrics, Queue, the mute button and "More" always stay. "Now playing view" goes first (the
 * side panel opens on it from Lyrics and Queue too), so a 1280 px window keeps Full screen and the Visualizer; the
 * Visualizer goes last, so it's on the bar at every width the bar is shown at (a zoomed-in browser too).
 */
export const COLLAPSE_ORDER: readonly CollapsibleControl[] = ["now-playing", "fullscreen", "devices", "volume-slider", "video", "visualizer"];

/** Which buttons exist at all: a track with a music video, Sonara Connect switched on, the Visualizer (Phase 44). */
export interface BarButtons {
  video: boolean;
  devices: boolean;
  visualizer?: boolean;
}

/** The width the controls need with some of them in "More". */
export function controlsWidth(collapsed: ReadonlySet<CollapsibleControl>, { video, devices, visualizer = false }: BarButtons): number {
  const group = (buttons: number, extra = 0) => (buttons > 0 ? buttons * BAR_BUTTON + (buttons - 1) * BAR_GAP + extra : 0);
  const panels = 2 + (collapsed.has("now-playing") ? 0 : 1) + (video && !collapsed.has("video") ? 1 : 0);
  const groups = [
    group(panels),
    devices && !collapsed.has("devices") ? group(1) : 0,
    group(1, collapsed.has("volume-slider") ? 0 : BAR_GAP + BAR_SLIDER),
    group(1 + (collapsed.has("fullscreen") ? 0 : 1) + (visualizer && !collapsed.has("visualizer") ? 1 : 0)),
  ].filter((w) => w > 0);
  return groups.reduce((sum, w) => sum + w, 0) + (groups.length - 1) * BAR_GROUP_GAP;
}

/**
 * Which controls go into "More" for the available width (unknown width: none). `video`, `devices` and `visualizer`:
 * whether those buttons exist at all.
 */
export function collapsedControls(width: number, options: BarButtons): Set<CollapsibleControl> {
  const collapsed = new Set<CollapsibleControl>();
  if (!Number.isFinite(width) || width <= 0) return collapsed;
  for (const control of COLLAPSE_ORDER) {
    if (controlsWidth(collapsed, options) <= width) break;
    if (control === "video" && !options.video) continue;
    if (control === "devices" && !options.devices) continue;
    if (control === "visualizer" && !options.visualizer) continue;
    collapsed.add(control);
  }
  return collapsed;
}

/**
 * A short, never-truncated quality label: "FLAC 16/44.1", "FLAC 44.1", "MP3 320", "Opus 160". Depth and rate only for
 * a lossless delivery (the original, or ALAC sent as FLAC); a lossy one shows its bitrate (Phase 36: never the
 * original's depth and rate).
 */
export function qualityShort(info: DeliveredQuality): string {
  const name = codecName(info.codec);
  const khz = info.sample_rate_hz ? String(Math.round(info.sample_rate_hz / 100) / 10) : null;
  if (deliveredLossless(info)) {
    if (info.bit_depth && khz) return `${name} ${info.bit_depth}/${khz}`;
    return khz ? `${name} ${khz}` : name;
  }
  return info.bitrate_kbps ? `${name} ${Math.round(info.bitrate_kbps)}` : name;
}

/**
 * Whether a stream counts as Hi-Res: a lossless delivery above 16 bits or 48 kHz, never a lossy one and never one
 * whose source analysis found signs of a lossy origin (`hiResDelivery` in `sound.ts`, which Sonara Desktop shares).
 */
export function isHiRes(info: Pick<DeliveredQuality, "lossless" | "transcoded" | "sample_rate_hz" | "bit_depth" | "authenticity"> & { codec?: string }): boolean {
  return hiResDelivery({ codec: info.codec ?? "", bitrate_kbps: null, ...info });
}
