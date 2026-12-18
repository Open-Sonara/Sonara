import type { HardwareAcceleration, VideoCaption, VideoHardware, VideoLink } from "@/lib/api/types";
import { formatDateTime } from "@/lib/utils/format";

export const VIDEO_KIND_LABELS: Record<string, string> = {
  official: "Official video",
  lyric: "Lyric video",
  live: "Live",
  acoustic: "Acoustic",
  visualizer: "Visualizer",
  user: "Added by you",
  alternate: "Alternate",
};

export function videoKindLabel(kind: string): string {
  return VIDEO_KIND_LABELS[kind] ?? kind.replace(/_/g, " ");
}

export const VIDEO_SOURCE_LABELS: Record<string, string> = { youtube: "YouTube", vimeo: "Vimeo", dailymotion: "Dailymotion", local: "Videos folder", upload: "Uploaded" };

/** Services whose videos play in their own embedded player. */
export const EMBEDDED_SOURCES = new Set(["youtube", "vimeo", "dailymotion"]);

export const VIDEO_QUALITIES = ["original", "1080p", "720p", "480p"] as const;

/** The video to offer for a track: the default confirmed one, else the first confirmed. */
export function playableLink(links: VideoLink[] | undefined): VideoLink | null {
  const confirmed = (links ?? []).filter((l) => l.status === "confirmed");
  return confirmed.find((l) => l.is_default) ?? confirmed[0] ?? null;
}

/**
 * Where a video starts when switching from audio: at the same moment only for the same recording
 * (video time = audio time + offset); otherwise from the beginning.
 */
export function videoStart(audioSeconds: number, link: Pick<VideoLink, "same_recording" | "sync_offset_ms">): { seconds: number; seamless: boolean } {
  if (!link.same_recording) return { seconds: 0, seamless: false };
  return { seconds: Math.max(0, audioSeconds + link.sync_offset_ms / 1000), seamless: true };
}

/** Where audio resumes after the video (audio time = video time − offset), or null for a different version. */
export function audioResume(videoSeconds: number, link: Pick<VideoLink, "same_recording" | "sync_offset_ms">): number | null {
  if (!link.same_recording) return null;
  return Math.max(0, videoSeconds - link.sync_offset_ms / 1000);
}

/** Whether to switch to video on its own for a new track. */
export function shouldAutoSwitch(link: VideoLink | null, preferVideo: boolean): boolean {
  return Boolean(link) && preferVideo;
}

/**
 * The privacy-enhanced YouTube embed, starting at `start` seconds, with the postMessage API for end and errors.
 * `muted` (Phase 32): it starts muted, which browsers always let play, while the song hands over to it.
 */
export function youtubeEmbedUrl(embedUrl: string, start: number, origin: string, { muted = false }: { muted?: boolean } = {}): string | null {
  let url: URL;
  try {
    url = new URL(embedUrl);
  } catch {
    return null;
  }
  const id = url.pathname.split("/").filter(Boolean).pop();
  if (!id || !/^[\w-]{6,20}$/.test(id)) return null;
  const out = new URL(`https://www.youtube-nocookie.com/embed/${id}`);
  out.searchParams.set("autoplay", "1");
  out.searchParams.set("playsinline", "1");
  out.searchParams.set("rel", "0");
  out.searchParams.set("enablejsapi", "1");
  out.searchParams.set("origin", origin);
  if (muted) out.searchParams.set("mute", "1");
  if (start >= 1) out.searchParams.set("start", String(Math.floor(start)));
  return out.toString();
}

/** `deviceId` (Phase 43): which of the listener's devices plays it, recorded with the transfer. */
export function streamUrlWithQuality(streamUrl: string, quality: string, deviceId?: string | null): string {
  const converted = quality !== "original" && quality !== "auto";
  if (!converted && !deviceId) return streamUrl;
  const [path, query = ""] = streamUrl.split("?");
  const params = new URLSearchParams(query);
  if (converted) params.set("quality", quality);
  if (deviceId) params.set("device_id", deviceId);
  return `${path}?${params.toString()}`;
}

/** "+1.2 s" / "−0.5 s" / "in sync". */
export function offsetText(ms: number): string {
  if (!ms) return "in sync";
  return `${ms > 0 ? "+" : "−"}${(Math.abs(ms) / 1000).toFixed(1)} s`;
}

/** A pasted YouTube address that the server will accept (watch, youtu.be, shorts, music.youtube). */
export function looksLikeYouTube(url: string): boolean {
  try {
    const u = new URL(url.trim());
    return /(^|\.)youtube\.com$|(^|\.)youtu\.be$|(^|\.)youtube-nocookie\.com$/.test(u.hostname);
  } catch {
    return false;
  }
}

/**
 * The service of a pasted video address the server accepts: YouTube, Vimeo (`vimeo.com/<id>`,
 * `player.vimeo.com/video/<id>`) or Dailymotion (`dailymotion.com/video/<id>`, `dai.ly/<id>`); null otherwise.
 */
export function videoLinkSource(url: string): "youtube" | "vimeo" | "dailymotion" | null {
  const text = url.trim();
  if (!/^https?:\/\//i.test(text)) return null;
  if (looksLikeYouTube(text)) return "youtube";
  // The same patterns the server accepts.
  if (/^https?:\/\/(?:www\.|player\.)?vimeo\.com\/(?:video\/|channels\/[\w-]+\/)?\d{3,12}(?:[/?#]|$)/i.test(text)) return "vimeo";
  if (/^https?:\/\/(?:(?:www\.)?dailymotion\.com\/(?:embed\/)?video\/|dai\.ly\/)[a-zA-Z0-9]{5,12}(?:[/?#_]|$)/i.test(text)) return "dailymotion";
  return null;
}

/**
 * An embedded Vimeo or Dailymotion player starting at `start` seconds, with autoplay: Vimeo takes `#t=<s>s`,
 * Dailymotion `start=<s>`. Only the services' own player hosts are accepted; anything else gives null.
 */
export function embedStartUrl(playback: { type: string; embed_url: string }, start: number): string | null {
  let url: URL;
  try {
    url = new URL(playback.embed_url);
  } catch {
    return null;
  }
  if (url.protocol !== "https:") return null;
  const seconds = Math.max(0, Math.floor(start));
  if (playback.type === "vimeo") {
    if (url.hostname !== "player.vimeo.com" || !/^\/video\/\d+$/.test(url.pathname)) return null;
    url.searchParams.set("dnt", "1");
    url.searchParams.set("autoplay", "1");
    url.hash = seconds >= 1 ? `t=${seconds}s` : "";
    return url.toString();
  }
  if (playback.type === "dailymotion") {
    if (url.hostname !== "www.dailymotion.com" || !/^\/embed\/video\/[A-Za-z0-9]+$/.test(url.pathname)) return null;
    url.searchParams.set("autoplay", "1");
    if (seconds >= 1) url.searchParams.set("start", String(seconds));
    else url.searchParams.delete("start");
    return url.toString();
  }
  return null;
}

// --- captions --------------------------------------------------------------------------------------------------

export const CAPTION_SOURCE_LABELS: Record<string, string> = {
  sidecar: "From a file next to the video",
  embedded: "Inside the video file",
  upload: "Uploaded",
};

export function captionSourceLabel(source: string): string {
  return CAPTION_SOURCE_LABELS[source] ?? source;
}

/** "Portuguese (pt-BR)", or just the label when there's no language or the label already shows it. */
export function captionTitle(caption: Pick<VideoCaption, "label" | "language">): string {
  const language = caption.language?.trim();
  if (!language) return caption.label;
  const label = caption.label.toLowerCase();
  const code = language.toLowerCase();
  if (label === code || label.includes(`(${code})`)) return caption.label;
  return `${caption.label} (${language})`;
}

/** Language codes the server accepts for uploaded captions: `en`, `pt-BR`. */
export function isCaptionLanguage(value: string): boolean {
  return /^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$/.test(value);
}

/** WebVTT or SubRip by file name. */
export function isCaptionFile(name: string): boolean {
  return /\.(vtt|srt)$/i.test(name);
}

/** The remembered captions choice, per user on this device: "off", or the language (or label) last picked. */
export const captionPreferenceKey = (userId: string) => `sonara.captions.${userId}`;

export type CaptionPreference = { kind: "off" } | { kind: "language"; value: string } | { kind: "label"; value: string };

export function parseCaptionPreference(raw: string | null): CaptionPreference {
  if (raw?.startsWith("lang:")) return { kind: "language", value: raw.slice(5) };
  if (raw?.startsWith("label:")) return { kind: "label", value: raw.slice(6) };
  return { kind: "off" };
}

export function serializeCaptionPreference(caption: Pick<VideoCaption, "language" | "label"> | null): string {
  if (!caption) return "off";
  return caption.language ? `lang:${caption.language}` : `label:${caption.label}`;
}

/** The caption to show for a remembered choice: same language (exact, then the base language), else same label. */
export function pickCaption<T extends Pick<VideoCaption, "id" | "language" | "label">>(captions: T[], pref: CaptionPreference): T | null {
  if (pref.kind === "off") return null;
  if (pref.kind === "label") return captions.find((c) => c.label === pref.value) ?? null;
  const want = pref.value.toLowerCase();
  return (
    captions.find((c) => c.language?.toLowerCase() === want) ??
    captions.find((c) => c.language && c.language.toLowerCase().split("-")[0] === want.split("-")[0]) ??
    null
  );
}

// --- hardware transcoding --------------------------------------------------------------------------------------

export const HARDWARE_OPTIONS: { value: HardwareAcceleration; label: string }[] = [
  { value: "none", label: "None (software, libx264)" },
  { value: "nvenc", label: "NVIDIA NVENC" },
  { value: "qsv", label: "Intel Quick Sync" },
  { value: "vaapi", label: "VA-API" },
  { value: "videotoolbox", label: "Apple VideoToolbox" },
];

/** The option label, marking encoders this FFmpeg build lacks. */
export function hardwareOptionLabel(option: { value: HardwareAcceleration; label: string }, hw: Pick<VideoHardware, "ffmpeg" | "encoders"> | undefined): string {
  if (option.value === "none" || !hw) return option.label;
  if (!hw.ffmpeg) return `${option.label} (no FFmpeg)`;
  return hw.encoders[option.value] ? option.label : `${option.label} (not in this FFmpeg)`;
}

export interface HardwareNotice {
  tone: "warning" | "error" | "info";
  text: string;
}

/** What to tell the administrator about the chosen encoder. */
export function hardwareNotices(choice: HardwareAcceleration | string, hw: VideoHardware | undefined): HardwareNotice[] {
  if (!hw) return [];
  const notices: HardwareNotice[] = [];
  if (!hw.ffmpeg) notices.push({ tone: "warning", text: "FFmpeg isn’t installed, so nothing is converted, with or without hardware." });
  else if (choice !== "none" && hw.encoders[choice as Exclude<HardwareAcceleration, "none">] === false) {
    const label = HARDWARE_OPTIONS.find((o) => o.value === choice)?.label ?? choice;
    notices.push({ tone: "warning", text: `This FFmpeg build has no ${label} encoder, so conversions use software instead.` });
  }
  if (choice === "vaapi" && !hw.vaapi_device_present) {
    notices.push({ tone: "warning", text: `The VA-API device ${hw.vaapi_device} isn’t there. Pass it to the container (for example /dev/dri), or set SONARA_VIDEO_VAAPI_DEVICE.` });
  }
  const problem = lastProblemText(hw.last_problem);
  if (problem) notices.push({ tone: "error", text: problem });
  return notices;
}

/** "Fell back to software at 28 Nov 2026, 14:03: <message>". */
export function lastProblemText(problem: VideoHardware["last_problem"], format: (iso: string) => string = formatDateTime): string | null {
  if (!problem?.message) return null;
  return problem.at ? `Fell back to software at ${format(problem.at)}: ${problem.message}` : `Fell back to software: ${problem.message}`;
}
