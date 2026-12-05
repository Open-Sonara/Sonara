import type { EqChain, EqPreset, StreamInfo, TrackLoudness } from "@/lib/api/types";
import { codecName } from "@/lib/library/track-mapping";
import { DEFAULT_EQ, GRAPHIC_FREQS, GRAPHIC_RANGE_DB, graphicBands, graphicGains, readEqSettings, sameChain, type EqSettings } from "@/lib/player/eq";
import { safeStorage } from "@/lib/utils/safe-storage";

// ---------------------------------------------------------------------------
// Playback preferences (stored in preferences.playback)

export type NormalizationMode = "off" | "track" | "album";

/**
 * Phase 34: buffering the next track while the current one plays (gapless playback and crossfades need it).
 * `auto` buffers except on a connection the browser reports as cellular or with Data Saver on.
 */
export type PreloadNext = "auto" | "always" | "off";

export interface PlaybackPrefs {
  /** Seconds, 0 = off. */
  crossfade_s: number;
  normalization: NormalizationMode;
  /** dB added to the normalization gain (-12…+12). */
  preamp_db: number;
  /** A built-in preset's key, `saved:<id>` for one of the listener's presets, or "custom". */
  eq_preset: string;
  /** The 10 graphic gains (EQ_BANDS order), kept for older players; zeros when the EQ isn't the graphic layout. */
  eq_gains: number[];
  /** Phase 32: the default equalizer (parametric bands, preamp, auto gain, on/off). The engine plays this. */
  eq: EqSettings;
  speed: number;
  /** Keep playing similar tracks when the queue runs out. */
  autoplay: boolean;
  /** Phase 34: when the next track is buffered ahead. */
  preload_next: PreloadNext;
}

export const EQ_BANDS = GRAPHIC_FREQS;
export const EQ_RANGE_DB = GRAPHIC_RANGE_DB;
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
  eq: DEFAULT_EQ,
  speed: 1,
  autoplay: true,
  preload_next: "auto",
};

export const SAVED_PRESET = "saved:";
const SAVED_KEY = /^saved:[0-9a-f-]{36}$/;

const clamp = (v: number, min: number, max: number) => Math.min(max, Math.max(min, v));
const num = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/** Reads `preferences.playback`, falling back to defaults for anything missing or invalid. */
export function readPlaybackPrefs(prefs: Record<string, unknown> | null | undefined): PlaybackPrefs {
  const raw = (prefs?.playback ?? {}) as Partial<PlaybackPrefs>;
  const gains = Array.isArray(raw.eq_gains) && raw.eq_gains.length === EQ_BANDS.length && raw.eq_gains.every(num) ? raw.eq_gains.map((g) => clamp(g, -EQ_RANGE_DB, EQ_RANGE_DB)) : flat;
  // Saved before Phase 32 (or by an older player that dropped `eq`): the 10 graphic gains become the same bands.
  const eq = readEqSettings(raw.eq) ?? { ...DEFAULT_EQ, bands: graphicBands(gains) };
  const preset = typeof raw.eq_preset === "string" && (raw.eq_preset in EQ_PRESETS || raw.eq_preset === "custom" || SAVED_KEY.test(raw.eq_preset)) ? raw.eq_preset : "flat";
  return {
    crossfade_s: num(raw.crossfade_s) ? clamp(Math.round(raw.crossfade_s), 0, MAX_CROSSFADE_S) : DEFAULT_PLAYBACK.crossfade_s,
    normalization: raw.normalization === "track" || raw.normalization === "album" ? raw.normalization : "off",
    preamp_db: num(raw.preamp_db) ? clamp(raw.preamp_db, -12, 12) : 0,
    eq_preset: preset,
    eq_gains: graphicGains(eq.bands) ?? flat,
    eq,
    speed: num(raw.speed) ? clamp(raw.speed, 0.5, 2) : 1,
    autoplay: typeof raw.autoplay === "boolean" ? raw.autoplay : true,
    preload_next: raw.preload_next === "always" || raw.preload_next === "off" ? raw.preload_next : "auto",
  };
}

/** The preset whose gains these are, or "custom". */
export function matchPreset(gains: number[]): string {
  const found = Object.entries(EQ_PRESETS).find(([, p]) => p.gains.every((g, i) => g === gains[i]));
  return found ? found[0] : "custom";
}

/** A built-in preset's chain (the graphic bands, preamp 0), or null. */
export function presetChain(key: string): EqChain | null {
  const preset = EQ_PRESETS[key];
  return preset ? { bands: graphicBands(preset.gains), preamp_db: 0 } : null;
}

/** The preset a chain is: a built-in one, one of the listener's (`saved:<id>`), or "custom". */
export function matchEqPreset(chain: EqChain, saved: readonly Pick<EqPreset, "id" | "bands" | "preamp_db">[] = []): string {
  const gains = graphicGains(chain.bands);
  if (gains && chain.preamp_db === 0) {
    const builtIn = matchPreset(gains);
    if (builtIn !== "custom") return builtIn;
  }
  const mine = saved.find((p) => sameChain(p, chain));
  return mine ? `${SAVED_PRESET}${mine.id}` : "custom";
}

/**
 * Applies a change to the playback settings, keeping the two forms of the EQ in step: a new `eq` updates the 10
 * graphic gains older players read, and new graphic gains (Sonara Desktop's 10-band editor) become `eq`'s bands.
 */
export function applyPlaybackPatch(prev: PlaybackPrefs, patch: Partial<PlaybackPrefs>): PlaybackPrefs {
  const next = { ...prev, ...patch };
  if (patch.eq && !patch.eq_gains) next.eq_gains = graphicGains(patch.eq.bands) ?? flat;
  else if (patch.eq_gains && !patch.eq) next.eq = { ...prev.eq, bands: graphicBands(patch.eq_gains), ...(patch.eq_preset && patch.eq_preset in EQ_PRESETS ? { preamp_db: 0 } : {}) };
  return next;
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
// Buffering ahead (Phase 34)

/** What the browser says about the connection (the Network Information API; Chromium only, mostly on Android). */
export interface ConnectionHints {
  saveData?: boolean;
  /** "wifi", "cellular", "ethernet", … where reported. */
  type?: string;
}

/** `navigator.connection` where the browser has it (Safari and Firefox don't), else null. */
export function currentConnection(): ConnectionHints | null {
  if (typeof navigator === "undefined") return null;
  return (navigator as Navigator & { connection?: ConnectionHints }).connection ?? null;
}

/**
 * Whether the next track may be buffered now. `auto` holds back on a metered connection: one the browser reports as
 * cellular, or with Data Saver on. Without a report (no `navigator.connection`) `auto` buffers, like `always`.
 */
export function preloadAllowed(pref: PreloadNext, connection: ConnectionHints | null | undefined): boolean {
  if (pref === "off") return false;
  if (pref === "always" || !connection) return true;
  return !connectionMetered(connection);
}

/**
 * Phase 36: whether the browser reports the connection as metered (cellular, or Data Saver on). Sent as `metered=`
 * with streams, so the "automatic" playback mode streams at data saver there. Without a report it isn't metered.
 */
export function connectionMetered(connection: ConnectionHints | null | undefined): boolean {
  return Boolean(connection) && (connection!.saveData === true || connection!.type === "cellular");
}

// ---------------------------------------------------------------------------
// iPhone and iPad: playing in the background

/**
 * iPhone and iPad, in every browser (they all use WebKit there): iOS stops sound that goes through Web Audio as soon as
 * the browser leaves the screen (another app, the lock screen), and a media element's volume is fixed there. A plain
 * `<audio>` element keeps playing. iPads that ask for desktop sites report a Mac with a touch screen.
 */
export function webAudioStopsInBackground(
  nav: Pick<Navigator, "userAgent" | "platform" | "maxTouchPoints"> | undefined = typeof navigator === "undefined" ? undefined : navigator,
): boolean {
  if (!nav) return false;
  if (/iPad|iPhone|iPod/.test(nav.userAgent)) return true;
  return nav.platform === "MacIntel" && (nav.maxTouchPoints ?? 0) > 1;
}

const SOUND_PROCESSING_KEY = "sonara:sound-processing-in-foreground";

/** On iPhone and iPad: whether this device processes the sound anyway (EQ, crossfades, levelling), which stops the
 *  music in the background. Off by default; kept on the device. */
export function soundProcessingChosen(storage: Pick<Storage, "getItem"> = safeStorage): boolean {
  return storage.getItem(SOUND_PROCESSING_KEY) === "1";
}

export function chooseSoundProcessing(on: boolean, storage: Pick<Storage, "setItem" | "removeItem"> = safeStorage): void {
  if (on) storage.setItem(SOUND_PROCESSING_KEY, "1");
  else storage.removeItem(SOUND_PROCESSING_KEY);
}

/** Whether the player routes the sound through Web Audio (the equalizer, crossfades, volume levelling, the in-app
 *  volume and the spectrum): everywhere except iPhone and iPad, where only when chosen on the device. */
export function usesSoundProcessing(): boolean {
  return !webAudioStopsInBackground() || soundProcessingChosen();
}

/**
 * Stops a media element's transfer for good: without its source the browser stops buffering it (pausing alone lets
 * it carry on). Emits "emptied" (and "abort" while loading), never "error".
 */
export function releaseMedia(el: HTMLMediaElement): void {
  el.pause();
  el.removeAttribute("src");
  el.load();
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

/** Phase 34: why a stream is requested (`purpose=`): playing it, buffering it ahead, an offline download, a sync. */
export type StreamPurpose = "stream" | "prefetch" | "offline" | "sync";

/**
 * Adds `formats=` (and `device_id=`, `purpose=`, Phase 36's `metered=`) to a stream URL, keeping any other
 * parameters.
 */
export function streamUrlWith(url: string, params: { formats?: string[]; deviceId?: string | null; purpose?: StreamPurpose; metered?: boolean }): string {
  const purpose = params.purpose && params.purpose !== "stream" ? params.purpose : null;
  if (!params.formats?.length && !params.deviceId && !purpose && !params.metered) return url;
  const [path, query = ""] = url.split("?");
  const search = new URLSearchParams(query);
  if (params.formats?.length) search.set("formats", params.formats.join(","));
  // The device's quality override (Settings → Devices) applies to streams that carry its id.
  if (params.deviceId) search.set("device_id", params.deviceId);
  // `stream` is the default and isn't sent.
  if (purpose) search.set("purpose", purpose);
  // Only sent when metered: the "automatic" playback mode then streams at data saver (other modes ignore it).
  if (params.metered) search.set("metered", "true");
  return `${path}?${search.toString()}`;
}

const khz = (hz: number) => {
  const k = hz / 1000;
  return Number.isInteger(k) ? String(k) : k.toFixed(1).replace(/\.0$/, "");
};

/** What the quality labels read from stream info (`bit_depth` and the Phase 36 facts are absent on older servers). */
export type DeliveredQuality = Pick<StreamInfo, "codec" | "bitrate_kbps" | "lossless" | "sample_rate_hz" | "transcoded"> &
  Partial<Pick<StreamInfo, "bit_depth" | "authenticity" | "verified_lossless" | "fallback" | "fallback_reason">>;

/** The only codec the server transcodes to losslessly ("lossless only" sends FLAC to a player that can't play ALAC). */
const LOSSLESS_TRANSCODE = "flac";

/**
 * Phase 36: whether what's delivered is lossless. Never a lossy transcode: a transcode counts only when it's to FLAC,
 * whatever else a server says.
 */
export function deliveredLossless(info: Pick<DeliveredQuality, "codec" | "lossless" | "transcoded">): boolean {
  return info.lossless && (!info.transcoded || info.codec.toLowerCase() === LOSSLESS_TRANSCODE);
}

/** Analysis verdicts that a lossless file may come from lossy audio (an upsampled MP3 in a FLAC, say). */
export function suspectAuthenticity(verdict: StreamInfo["authenticity"] | null | undefined): boolean {
  return verdict === "possible_lossy_origin" || verdict === "likely_lossy_origin";
}

/**
 * Hi-Res: a lossless delivery above 16 bits or 48 kHz. Never a lossy one (whatever its source), and never one whose
 * source analysis found signs of a lossy origin.
 */
export function hiResDelivery(info: DeliveredQuality): boolean {
  return deliveredLossless(info) && !suspectAuthenticity(info.authenticity) && ((info.bit_depth ?? 0) > 16 || (info.sample_rate_hz ?? 0) > 48_000);
}

/**
 * Stream info with the bit depth of what's delivered: a Phase 36 server says it (null for a lossy delivery, and the
 * fallback asset's own on a fallback); for an older server, the track's, only while the original file is sent.
 */
export function withDeliveredDepth(info: StreamInfo, trackBitDepth: number | null | undefined): DeliveredQuality {
  if (info.audio_file_id !== undefined) return info;
  return { ...info, bit_depth: info.transcoded ? null : (trackBitDepth ?? null) };
}

/** "FLAC 24/96", "MP3 320 kbps", "Opus 160 kbps · transcoded", "FLAC 24/96 · transcoded" (ALAC sent as FLAC). */
export function qualityBadge(info: DeliveredQuality): string {
  const name = codecName(info.codec);
  let label: string;
  if (deliveredLossless(info)) {
    label = info.bit_depth && info.sample_rate_hz ? `${name} ${info.bit_depth}/${khz(info.sample_rate_hz)}` : info.sample_rate_hz ? `${name} ${khz(info.sample_rate_hz)} kHz` : name;
  } else {
    label = info.bitrate_kbps ? `${name} ${Math.round(info.bitrate_kbps)} kbps` : name;
  }
  return info.transcoded ? `${label} · transcoded` : label;
}

/**
 * Phase 36: what the player says about a stream beyond the badge, in order: lossless or lossy (a lossy delivery is
 * never called lossless, even from a lossless original), Hi-Res, the source analysis's caution, and a fallback.
 */
export function qualityNotes(info: DeliveredQuality): string[] {
  const notes: string[] = [];
  const lossless = deliveredLossless(info);
  if (lossless) notes.push(hiResDelivery(info) ? "Hi-Res lossless" : "lossless");
  else notes.push(info.transcoded ? "lossy (transcoded for streaming)" : "lossy");
  if (lossless && info.verified_lossless) notes.push("source verified lossless");
  if (lossless && suspectAuthenticity(info.authenticity)) notes.push("the source may come from lossy audio");
  if (info.fallback_reason === "preferred_unreachable") notes.push("another version: the preferred one can’t be reached right now");
  else if (info.fallback_reason === "previous_variant") notes.push("the previous version’s stream while the new one’s is prepared");
  else if (info.fallback) notes.push("another version of this recording");
  return notes;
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
