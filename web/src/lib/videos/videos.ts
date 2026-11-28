import type { VideoLink } from "@/lib/api/types";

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

export const VIDEO_SOURCE_LABELS: Record<string, string> = { youtube: "YouTube", local: "Videos folder", upload: "Uploaded" };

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

/** The privacy-enhanced YouTube embed, starting at `start` seconds, with the postMessage API for end and errors. */
export function youtubeEmbedUrl(embedUrl: string, start: number, origin: string): string | null {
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
  if (start >= 1) out.searchParams.set("start", String(Math.floor(start)));
  return out.toString();
}

export function streamUrlWithQuality(streamUrl: string, quality: string): string {
  if (quality === "original" || quality === "auto") return streamUrl;
  const [path, query = ""] = streamUrl.split("?");
  const params = new URLSearchParams(query);
  params.set("quality", quality);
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
