import type { StreamInfo, TrackLoudness } from "@/lib/api/types";
import { codecName } from "@/lib/library/track-mapping";

// ---------------------------------------------------------------------------
// Playback preferences (stored in preferences.playback)

export type NormalizationMode = "off" | "track" | "album";

export interface PlaybackPrefs {
  /** Seconds, 0 = off. */
  crossfade_s: number;
  normalization: NormalizationMode;
  /** dB added to the normalization gain (-12…+12). */
  preamp_db: number;
  eq_preset: string;
  /** dB per band, EQ_BANDS order. */
  eq_gains: number[];
  speed: number;
  /** Keep playing similar tracks when the queue runs out. */
  autoplay: boolean;
}

export const EQ_BANDS = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000] as const;
export const EQ_RANGE_DB = 12;
export const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2] as const;
export const MAX_CROSSFADE_S = 12;

const flat = EQ_BANDS.map(() => 0);

export const EQ_PRESETS: Record<string, { label: string; gains: number[] }> = {
  flat: { label: "Flat", gains: flat },
  bass: { label: "Bass boost", gains: [6, 5, 4, 2, 0, 0, 0, 0, 0, 0] },
  treble: { label: "Treble boost", gains: [0, 0, 0, 0, 0, 1, 2, 4, 5, 6] },
  vocal: { label: "Vocal", gains: [-2, -2, -1, 1, 3, 4, 3, 1, 0, -1] },
  rock: { label: "Rock", gains: [4, 3, 1, -1, -2, -1, 1, 3, 4, 4] },
  electronic: { label: "Electronic", gains: [5, 4, 1, 0, -2, 1, 0, 1, 4, 5] },
  acoustic: { label: "Acoustic", gains: [3, 3, 2, 1, 1, 1, 2, 3, 2, 2] },
  late_night: { label: "Late night (quieter lows)", gains: [-4, -3, -2, 0, 1, 1, 1, 0, -1, -2] },
};

export const DEFAULT_PLAYBACK: PlaybackPrefs = {
  crossfade_s: 0,
  normalization: "off",
  preamp_db: 0,
  eq_preset: "flat",
  eq_gains: flat,
  speed: 1,
  autoplay: true,
};

const clamp = (v: number, min: number, max: number) => Math.min(max, Math.max(min, v));
const num = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/** Reads `preferences.playback`, falling back to defaults for anything missing or invalid. */
export function readPlaybackPrefs(prefs: Record<string, unknown> | null | undefined): PlaybackPrefs {
  const raw = (prefs?.playback ?? {}) as Partial<PlaybackPrefs>;
  const gains = Array.isArray(raw.eq_gains) && raw.eq_gains.length === EQ_BANDS.length && raw.eq_gains.every(num) ? raw.eq_gains.map((g) => clamp(g, -EQ_RANGE_DB, EQ_RANGE_DB)) : flat;
  return {
    crossfade_s: num(raw.crossfade_s) ? clamp(Math.round(raw.crossfade_s), 0, MAX_CROSSFADE_S) : DEFAULT_PLAYBACK.crossfade_s,
    normalization: raw.normalization === "track" || raw.normalization === "album" ? raw.normalization : "off",
    preamp_db: num(raw.preamp_db) ? clamp(raw.preamp_db, -12, 12) : 0,
    eq_preset: typeof raw.eq_preset === "string" && (raw.eq_preset in EQ_PRESETS || raw.eq_preset === "custom") ? raw.eq_preset : "flat",
    eq_gains: gains,
    speed: num(raw.speed) ? clamp(raw.speed, 0.5, 2) : 1,
    autoplay: typeof raw.autoplay === "boolean" ? raw.autoplay : true,
  };
}

/** The preset whose gains these are, or "custom". */
export function matchPreset(gains: number[]): string {
  const found = Object.entries(EQ_PRESETS).find(([, p]) => p.gains.every((g, i) => g === gains[i]));
  return found ? found[0] : "custom";
}

// ---------------------------------------------------------------------------
// Normalization

/**
 * Linear gain for a track: its ReplayGain (track, or album gain when the
 * queue is an album) plus the preamp, limited by the peak so it can't clip.
 * Unknown loudness plays at unity: nothing is guessed.
 */
export function normalizationGain(
  loudness: Pick<TrackLoudness, "track_gain_db" | "album_gain_db" | "peak"> | null | undefined,
  mode: NormalizationMode,
  contextType: string | null | undefined,
  preampDb = 0,
): number {
  if (mode === "off" || !loudness) return 1;
  const albumGain = mode === "album" && contextType === "album" ? loudness.album_gain_db : null;
  const db = num(albumGain) ? albumGain : loudness.track_gain_db;
  if (!num(db)) return 1;
  let gain = 10 ** ((db + preampDb) / 20);
  if (num(loudness.peak) && loudness.peak > 0) gain = Math.min(gain, 1 / loudness.peak);
  return gain;
}

// ---------------------------------------------------------------------------
// Crossfade

interface Positioned {
  album?: { id: string } | null;
  track_number?: number | null;
  disc_number?: number | null;
}

/** Consecutive tracks of one album, in order (these stay gapless, never crossfaded). */
export function isAlbumContinuation(current: Positioned, next: Positioned): boolean {
  if (!current.album || !next.album || current.album.id !== next.album.id) return false;
  const cd = current.disc_number ?? 1;
  const nd = next.disc_number ?? 1;
  const ct = current.track_number;
  const nt = next.track_number;
  if (ct == null || nt == null) return true; // same album, order unknown: keep it gapless
  return (nd === cd && nt === ct + 1) || (nd === cd + 1 && nt === 1);
}

export function shouldCrossfade(seconds: number, current: Positioned, next: Positioned | null): boolean {
  return seconds > 0 && next !== null && !isAlbumContinuation(current, next);
}

/** When to start fading into the next track (never before the track's midpoint). */
export function crossfadeStartAt(durationS: number, seconds: number): number | null {
  if (!num(durationS) || durationS <= 0 || seconds <= 0) return null;
  return Math.max(durationS / 2, durationS - seconds);
}

/** Start buffering the next track this many seconds before the end. */
export function preloadLeadSeconds(crossfadeS: number): number {
  return Math.max(30, crossfadeS + 15);
}

// ---------------------------------------------------------------------------
// Streaming formats and quality badge

export const FORMAT_PROBES: { codec: string; mime: string }[] = [
  { codec: "flac", mime: "audio/flac" },
  { codec: "opus", mime: 'audio/ogg; codecs="opus"' },
  { codec: "aac", mime: 'audio/mp4; codecs="mp4a.40.2"' },
  { codec: "mp3", mime: "audio/mpeg" },
  { codec: "vorbis", mime: 'audio/ogg; codecs="vorbis"' },
  { codec: "pcm", mime: 'audio/wav; codecs="1"' },
  { codec: "alac", mime: 'audio/mp4; codecs="alac"' },
];

/** Codecs this browser says it can play (`canPlayType` → "probably"/"maybe"). */
export function playableFormats(canPlayType: (mime: string) => string): string[] {
  return FORMAT_PROBES.filter((p) => {
    try {
      return canPlayType(p.mime) !== "";
    } catch {
      return false;
    }
  }).map((p) => p.codec);
}

/** Adds `formats=` to a stream URL (keeping any other parameters). */
export function streamUrlWith(url: string, params: { formats?: string[]; deviceId?: string | null }): string {
  if (!params.formats?.length && !params.deviceId) return url;
  const [path, query = ""] = url.split("?");
  const search = new URLSearchParams(query);
  if (params.formats?.length) search.set("formats", params.formats.join(","));
  // The device's quality override (Settings → Devices) applies to streams that carry its id.
  if (params.deviceId) search.set("device_id", params.deviceId);
  return `${path}?${search.toString()}`;
}

const khz = (hz: number) => {
  const k = hz / 1000;
  return Number.isInteger(k) ? String(k) : k.toFixed(1).replace(/\.0$/, "");
};

/** "FLAC 24/96", "MP3 320 kbps", "Opus 160 kbps · transcoded". */
export function qualityBadge(info: Pick<StreamInfo, "codec" | "bitrate_kbps" | "lossless" | "sample_rate_hz" | "transcoded"> & { bit_depth?: number | null }): string {
  const name = codecName(info.codec);
  let label: string;
  if (info.lossless && !info.transcoded) {
    label = info.bit_depth && info.sample_rate_hz ? `${name} ${info.bit_depth}/${khz(info.sample_rate_hz)}` : info.sample_rate_hz ? `${name} ${khz(info.sample_rate_hz)} kHz` : name;
  } else {
    label = info.bitrate_kbps ? `${name} ${Math.round(info.bitrate_kbps)} kbps` : name;
  }
  return info.transcoded ? `${label} · transcoded` : label;
}

// ---------------------------------------------------------------------------
// Sleep timer

export type SleepTimer = { kind: "minutes"; endsAt: number; minutes: number } | { kind: "track"; uid: string } | null;

export const SLEEP_OPTIONS = [5, 15, 30, 45, 60, 90] as const;

/** "12:05 left" for a minutes timer. */
export function sleepRemaining(timer: SleepTimer, now: number): string | null {
  if (!timer || timer.kind !== "minutes") return null;
  const ms = Math.max(0, timer.endsAt - now);
  const totalS = Math.ceil(ms / 1000);
  return `${Math.floor(totalS / 60)}:${String(totalS % 60).padStart(2, "0")} left`;
}

/** Dispatched on `window` when the browser refuses to start playback without a user gesture. */
export const AUTOPLAY_BLOCKED_EVENT = "sonara:autoplay-blocked";
