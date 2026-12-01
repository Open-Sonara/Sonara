import type { ApiTrack, TrackFormat } from "@/lib/api/types";
import type { Track } from "@/lib/player/types";

export const ARTWORK_SIZES = [64, 128, 256, 512] as const;
export type ArtworkSize = (typeof ARTWORK_SIZES)[number];

/** Adds `?size=` so the API serves a WebP thumbnail of at least that size. */
export function artworkUrl(url: string | null | undefined, size: ArtworkSize): string | null {
  if (!url) return null;
  if (/[?&]size=\d+/.test(url)) return url.replace(/([?&]size=)\d+/, `$1${size}`);
  return `${url}${url.includes("?") ? "&" : "?"}size=${size}`;
}

/** API track → player track (the stream URL is used directly as the <audio> source). */
export function toPlayerTrack(track: ApiTrack): Track {
  return {
    id: track.id,
    title: track.title,
    artists: track.artists.map((a) => ({ id: a.id, name: a.name })),
    album: track.album ? { id: track.album.id, title: track.album.title } : null,
    duration_ms: track.duration_ms,
    artwork_url: track.artwork_url,
    stream_url: track.stream_url,
    composition_id: track.composition_id ?? null,
    playability: track.format?.playability ?? "native",
    liked: track.liked ?? false,
    explicit: track.explicit ?? null,
    track_number: track.track_number,
    disc_number: track.disc_number,
    loudness: track.loudness ?? null,
    bit_depth: track.format?.bit_depth ?? null,
    lyrics: track.lyrics,
    segment: track.segment ?? null,
    // Phase 31: only when the server reports it (servers that store everything locally leave it out).
    ...(track.availability ? { availability: track.availability } : {}),
    ...(track.media_key ? { media_key: track.media_key } : {}),
  };
}

/**
 * Every track can be streamed: files browsers can't decode are transcoded by
 * the server (Phase 8). Kept as a predicate so callers stay unchanged.
 */
export function isPlayable(track: { playability?: string; format?: { playability: string } | null }): boolean {
  void track;
  return true;
}

/** The browser can't decode the original, so the server converts it while streaming. */
export function needsTranscoding(track: { playability?: string; format?: { playability: string } | null }): boolean {
  return (track.playability ?? track.format?.playability ?? "native") === "requires_transcoding";
}

export const TRANSCODING_REQUIRED_MESSAGE =
  "Browsers can’t play this file’s format, so the server converts it while streaming. That needs FFmpeg on the server.";

export interface PreparedPlayback {
  tracks: Track[];
  /** Index into `tracks` to start from (-1 when nothing is playable). */
  startIndex: number;
  /** Tracks left out because they need transcoding. */
  skipped: number;
  /** The requested start track itself was unplayable. */
  startUnplayable: boolean;
}

/**
 * Builds a playable queue from API tracks: drops tracks that need transcoding
 * and maps the requested start position onto the filtered list (moving to the
 * next playable track when the requested one can't play).
 */
export function preparePlayback(source: ApiTrack[], startIndex = 0): PreparedPlayback {
  const tracks: Track[] = [];
  let mappedStart = -1;
  let skipped = 0;
  let startUnplayable = false;
  source.forEach((track, i) => {
    if (!isPlayable(track)) {
      skipped += 1;
      if (i === startIndex) startUnplayable = true;
      return;
    }
    if (mappedStart === -1 && i >= startIndex) mappedStart = tracks.length;
    tracks.push(toPlayerTrack(track));
  });
  if (mappedStart === -1) mappedStart = tracks.length > 0 ? 0 : -1;
  return { tracks, startIndex: mappedStart, skipped, startUnplayable };
}

const CODEC_NAMES: Record<string, string> = {
  flac: "FLAC",
  alac: "ALAC",
  mp3: "MP3",
  aac: "AAC",
  m4a: "AAC",
  opus: "Opus",
  vorbis: "Vorbis",
  ogg: "Vorbis",
  wav: "WAV",
  pcm: "WAV",
  aiff: "AIFF",
  wma: "WMA",
  ape: "APE",
  wavpack: "WavPack",
  dsd: "DSD",
};

export function codecName(codec: string | null | undefined): string {
  if (!codec) return "Unknown";
  return CODEC_NAMES[codec.toLowerCase()] ?? codec.toUpperCase();
}

function sampleRateLabel(hz: number): string {
  const khz = hz / 1000;
  return Number.isInteger(khz) ? String(khz) : khz.toFixed(1).replace(/\.0$/, "");
}

/** "FLAC 24/96", "FLAC 16/44.1", "MP3 320", "Opus" … */
/** "FLAC 24/96", "MP3 320"; empty for parts of a compilation, which own no file. */
export function formatLabel(format: TrackFormat | null | undefined): string {
  if (!format) return "";
  const name = codecName(format.codec);
  if (format.lossless) {
    if (format.bit_depth && format.sample_rate_hz) return `${name} ${format.bit_depth}/${sampleRateLabel(format.sample_rate_hz)}`;
    if (format.sample_rate_hz) return `${name} ${sampleRateLabel(format.sample_rate_hz)} kHz`;
    return name;
  }
  return format.bitrate_kbps ? `${name} ${Math.round(format.bitrate_kbps)}` : name;
}

export interface QualitySummary {
  label: string;
  lossless: boolean;
  /** Labels of every distinct format, for a tooltip when mixed. */
  variants: string[];
}

/** One badge for a set of tracks (an album): the shared format, or the range when mixed. */
export function qualitySummary(formats: TrackFormat[]): QualitySummary | null {
  if (formats.length === 0) return null;
  const variants = [...new Set(formats.map(formatLabel))];
  const lossless = formats.every((f) => f.lossless);
  if (variants.length === 1) return { label: variants[0], lossless, variants };
  const codecs = [...new Set(formats.map((f) => codecName(f.codec)))];
  if (codecs.length === 1 && lossless) {
    const best = formats.reduce((a, b) =>
      (b.bit_depth ?? 0) * 1e6 + (b.sample_rate_hz ?? 0) > (a.bit_depth ?? 0) * 1e6 + (a.sample_rate_hz ?? 0) ? b : a,
    );
    return { label: `${codecs[0]} up to ${formatLabel(best).replace(`${codecs[0]} `, "")}`, lossless, variants };
  }
  return { label: lossless ? "Lossless, mixed formats" : "Mixed quality", lossless, variants };
}

export function totalDurationMs(tracks: { duration_ms: number }[]): number {
  return tracks.reduce((sum, t) => sum + (t.duration_ms || 0), 0);
}

/** Groups album tracks by disc (a missing disc number counts as disc 1). */
export function groupByDisc<T extends { disc_number: number | null }>(tracks: T[]): { disc: number; tracks: T[] }[] {
  const groups = new Map<number, T[]>();
  for (const track of tracks) {
    const disc = track.disc_number ?? 1;
    const list = groups.get(disc) ?? [];
    list.push(track);
    groups.set(disc, list);
  }
  return [...groups.entries()].sort(([a], [b]) => a - b).map(([disc, list]) => ({ disc, tracks: list }));
}

/** "1 hr 12 min", "38 min", "45 sec". */
export function formatLongDuration(ms: number): string {
  const totalSeconds = Math.round(ms / 1000);
  if (totalSeconds < 60) return `${totalSeconds} sec`;
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.round((totalSeconds % 3600) / 60);
  if (hours === 0) return `${minutes} min`;
  return minutes ? `${hours} hr ${minutes} min` : `${hours} hr`;
}
