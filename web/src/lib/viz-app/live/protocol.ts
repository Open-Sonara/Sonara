/**
 * Sonara Visualizer (Phase 44, builder S3): the words of `/ws/visualizer` and of the BroadcastChannel between tabs of one
 * browser, as `contracts-live.md` describes them (the server: `server/sonara/services/visualizer/live/messages.py`).
 *
 * No runtime import of the engine here: the doorbell in the shell's first load uses this file, and frames are packed by
 * `./frames.ts`, which only the links load. Not desktop-synced; no `next/*` imports.
 */
import type { Basis } from "@/lib/visualizer/analysis/frame";

export const VERSION = 1;
export const MAX_HZ = 30;

export type Role = "source" | "display" | "overlay" | "reader";
export const STREAMS = ["state", "preset", "palette", "performance", "levels", "bands", "beats", "waveform"] as const;
export type Stream = (typeof STREAMS)[number];
/** What moves with the music; the rest comes when it changes. */
export const ANALYSIS_STREAMS: readonly Stream[] = ["levels", "bands", "beats", "waveform"];
/** What a receiver gets when it doesn't say (`waveform` only when asked for). */
export const DEFAULT_STREAMS: readonly Stream[] = ["state", "preset", "palette", "levels", "bands", "beats"];

export type Mode = "off" | "view" | "immersive" | "ambient";
const MODES: readonly Mode[] = ["off", "view", "immersive", "ambient"];
/** Why a player's picture isn't live: the engine's codes (`WhyCode`), the same on both sides. */
export type WhyCode = "embed" | "device" | "elsewhere" | "ios" | "no_web_audio" | "not_started" | "silent" | "failed" | "other";
export const WHY_CODES: readonly WhyCode[] = ["embed", "device", "elsewhere", "ios", "no_web_audio", "not_started", "silent", "failed", "other"];
const BASES: readonly Basis[] = ["measured", "estimated", "stored", "simulated", "none"];

/** What a player says about what it plays. `at`: when this was true, on the server's clock (in one browser: `Date.now()`). */
export interface WireState {
  track_id: string | null;
  position: number;
  duration: number;
  playing: boolean;
  rate: number;
  at: number;
  basis: Basis;
  reason: WhyCode | null;
  mode: Mode;
}

/** What a receiver may know about the track. Overlays get `key` and the ticked fields, `artwork` true instead of an id. */
export interface WireTrack {
  id?: string;
  key?: string;
  title?: string;
  artists?: string[];
  album?: string | null;
  artwork_id?: string | null;
  artwork?: boolean;
  explicit?: boolean;
}

export interface SessionInfo {
  session: string;
  name: string;
  device_type: string;
  online: boolean;
  active: boolean;
  /** Its page is connected: frames can come. */
  live: boolean;
}

export interface FollowedSession {
  session: string | null;
  name: string | null;
  device_type: string | null;
  live: boolean;
}

export type Controls = Record<string, number | boolean | string>;

export interface PresetInfo {
  ref: string | null;
  controls: Controls;
  /** Only for something that isn't saved; check it with the engine's `normalize` before it's drawn. */
  document: unknown;
}

export interface PaletteInfo {
  colors: string[];
  source: string;
}

/** How the picture runs on a player (`visualizer.performance.updated`): numbers and codes only. */
export interface PerformanceInfo {
  fps: number | null;
  frame_ms: number | null;
  backend: "webgl2" | "canvas2d" | "lite" | null;
  /** The quality profile it draws at (`battery` … `ultra`, `custom`). */
  profile: string | null;
  /** Pixels per CSS pixel. */
  scale: number | null;
  /** The device lowered the quality to keep up. */
  reduced: boolean;
}

/** What the Displays page (or a workflow) tells a display. `follow` and `name` are already done on the server. */
export type Command =
  | { action: "preset"; ref: string | null }
  | { action: "name"; name: string }
  | { action: "brightness"; value: number }
  | { action: "reload" }
  | { action: "follow"; session: string | null };

export type ReportEvent = "started" | "ended" | "preset" | "fallback" | "slow" | "error" | "context_lost";

/** What became of the picture: codes only, never text, names or shader code. */
export interface Report {
  event: ReportEvent;
  preset_ref?: string | null;
  previous_preset_ref?: string | null;
  mode?: Exclude<Mode, "off">;
  backend?: "webgl2" | "canvas2d" | "lite";
  cause?: "person" | "rule" | "rotation" | "flow" | "theme" | "timeline" | "fallback";
  code?: string;
  seconds?: number;
}

export const CLOSE = {
  BAD_HELLO: 4400,
  UNAUTHENTICATED: 4401,
  FORBIDDEN: 4403,
  UNKNOWN_DEVICE: 4404,
  NO_HELLO: 4408,
  REPLACED: 4409,
  CUT_OFF: 4410,
  OFF: 4423,
  TOO_MANY: 4429,
  FLOOD: 1008,
} as const;

export type ByeReason =
  | "unauthenticated"
  | "revoked"
  | "signed_out"
  | "scope"
  | "user_id"
  | "permission"
  | "off"
  | "maintenance"
  | "demo"
  | "not_shared"
  | "unknown_device"
  | "replaced"
  | "cut_off"
  | "too_many"
  | "no_hello"
  | "bad_hello"
  | "closed";

/** Any message: an object with a `type`. Everything else in it is read by the functions below. */
export type Message = { type: string } & Record<string, unknown>;

/** Messages bigger than this aren't read (the server's limit for a preset with its document is 64 KB). */
const MAX_TEXT = 128 * 1024;

export function messageOf(data: unknown): Message | null {
  let value = data;
  if (typeof data === "string") {
    if (data.length > MAX_TEXT) return null;
    try {
      value = JSON.parse(data);
    } catch {
      return null;
    }
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const type = (value as { type?: unknown }).type;
  return typeof type === "string" && type.length <= 40 ? (value as Message) : null;
}

// ---------------------------------------------------------------------------------------------------------------------
// Reading what comes in: only what is described, in the described shape

const finite = (x: unknown): x is number => typeof x === "number" && Number.isFinite(x);
const text = (x: unknown, max = 200): string | null => (typeof x === "string" && x.length <= max ? x : null);
const ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function idOf(x: unknown): string | null {
  return typeof x === "string" && ID.test(x) ? x.toLowerCase() : null;
}

export function readState(raw: unknown): WireState | null {
  if (!raw || typeof raw !== "object") return null;
  const s = raw as Record<string, unknown>;
  const basis = BASES.includes(s.basis as Basis) ? (s.basis as Basis) : "none";
  return {
    track_id: idOf(s.track_id),
    position: finite(s.position) ? Math.max(0, s.position) : 0,
    duration: finite(s.duration) ? Math.max(0, s.duration) : 0,
    playing: s.playing === true,
    rate: finite(s.rate) && s.rate > 0 && s.rate <= 16 ? s.rate : 1,
    at: finite(s.at) ? s.at : 0,
    basis,
    reason: basis !== "measured" && WHY_CODES.includes(s.reason as WhyCode) ? (s.reason as WhyCode) : null,
    mode: MODES.includes(s.mode as Mode) ? (s.mode as Mode) : "off",
  };
}

export function readTrack(raw: unknown): WireTrack | null {
  if (!raw || typeof raw !== "object") return null;
  const t = raw as Record<string, unknown>;
  const out: WireTrack = {};
  const id = idOf(t.id);
  if (id) out.id = id;
  const key = text(t.key, 64);
  if (key) out.key = key;
  const title = text(t.title, 500);
  if (title !== null) out.title = title;
  if (Array.isArray(t.artists)) out.artists = t.artists.filter((a): a is string => typeof a === "string").slice(0, 20);
  if (t.album === null || typeof t.album === "string") out.album = t.album === null ? null : t.album.slice(0, 500);
  if ("artwork_id" in t) out.artwork_id = idOf(t.artwork_id);
  if (typeof t.artwork === "boolean") out.artwork = t.artwork;
  if (typeof t.explicit === "boolean") out.explicit = t.explicit;
  return out;
}

export function readFollowed(raw: Message): FollowedSession {
  return { session: idOf(raw.session), name: text(raw.name), device_type: text(raw.device_type, 40), live: raw.live === true };
}

export function readSessions(raw: unknown): SessionInfo[] {
  if (!Array.isArray(raw)) return [];
  const out: SessionInfo[] = [];
  for (const item of raw.slice(0, 50)) {
    if (!item || typeof item !== "object") continue;
    const s = item as Record<string, unknown>;
    const session = idOf(s.session);
    if (!session) continue;
    out.push({ session, name: text(s.name) ?? "", device_type: text(s.device_type, 40) ?? "", online: s.online === true, active: s.active === true, live: s.live === true });
  }
  return out;
}

export function readControls(raw: unknown): Controls {
  const out: Controls = {};
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return out;
  for (const [key, value] of Object.entries(raw).slice(0, 64)) {
    if (!/^[A-Za-z0-9_-]{1,64}$/.test(key)) continue;
    if (typeof value === "boolean" || finite(value) || (typeof value === "string" && value.length <= 64)) out[key] = value;
  }
  return out;
}

export function readPreset(raw: Message): PresetInfo {
  const ref = text(raw.ref);
  return { ref, controls: readControls(raw.controls), document: raw.document && typeof raw.document === "object" ? raw.document : null };
}

export function readPalette(raw: Message): PaletteInfo | null {
  if (!Array.isArray(raw.colors)) return null;
  const colors = raw.colors.filter((c): c is string => typeof c === "string" && /^#[0-9a-fA-F]{6}$/.test(c)).slice(0, 6);
  return colors.length ? { colors, source: text(raw.source, 40) ?? "preset" } : null;
}

export function readCommand(raw: Message): Command | null {
  switch (raw.action) {
    case "preset":
      return { action: "preset", ref: text(raw.ref) };
    case "name": {
      const name = text(raw.name, 80);
      return name ? { action: "name", name } : null;
    }
    case "brightness":
      return finite(raw.value) ? { action: "brightness", value: Math.max(0.05, Math.min(1, raw.value)) } : null;
    case "reload":
      return { action: "reload" };
    case "follow":
      return { action: "follow", session: idOf(raw.session) };
    default:
      return null;
  }
}

export function readStreams(raw: unknown): Stream[] {
  return Array.isArray(raw) ? STREAMS.filter((s) => raw.includes(s)) : [];
}

/** Where the player is now: its position moved on by its speed since `at`, never past the end. */
export function positionAt(state: Pick<WireState, "position" | "duration" | "playing" | "rate" | "at">, now: number): number {
  const moved = state.playing ? (state.rate * Math.max(0, now - state.at)) / 1000 : 0;
  const position = state.position + moved;
  return Math.max(0, state.duration > 0 ? Math.min(state.duration, position) : position);
}

// ---------------------------------------------------------------------------------------------------------------------
// In one browser

/** Every tab of one person in this browser; another person's tabs don't hear it. */
export function channelName(userId: string): string {
  return `sonara-visualizer:${userId}`;
}

export interface Envelope {
  v: 1;
  /** Who sends: a display's id or the player's tab. */
  from: string;
  /** Null: everybody. */
  to: string | null;
  /** The player it's about (its device id). */
  session: string | null;
  m: Message;
}

export function envelopeOf(data: unknown): Envelope | null {
  if (!data || typeof data !== "object") return null;
  const e = data as Record<string, unknown>;
  const m = messageOf(e.m);
  const from = text(e.from, 64);
  if (e.v !== 1 || !m || !from) return null;
  return { v: 1, from, to: text(e.to, 64), session: idOf(e.session), m };
}

// ---------------------------------------------------------------------------------------------------------------------

export function socketUrl(location: Pick<Location, "protocol" | "host">): string {
  return `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/visualizer`;
}

export function newId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const hex = Array.from({ length: 32 }, () => Math.floor(Math.random() * 16).toString(16));
  hex[12] = "4";
  hex[16] = ((parseInt(hex[16], 16) & 3) | 8).toString(16);
  const h = hex.join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}
