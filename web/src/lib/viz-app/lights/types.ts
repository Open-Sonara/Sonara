/**
 * Sonara Visualizer (Phase 44): lamps that follow the music (docs/API.md, "Lights"; server `schemas/visualizer_lights.py`).
 * Not desktop-synced; no `next/*` imports.
 */
import type { UUID } from "@/lib/api/types";

export type LightKind = "wled" | "home_assistant" | "hue" | "openrgb";
export type Side = "left" | "center" | "right";
export type Band = "bass" | "mid" | "treble" | "all";

/** A light as somebody who may use it sees it: no address, nothing about its key. */
export interface Light {
  id: UUID;
  name: string;
  kind: LightKind;
  zones: { id: string; name: string; side: Side; band: Band }[];
  max_brightness: number;
  /** Fast enough, and the administrator allows pulses. */
  follows_beats: boolean;
  status: DeviceStatus;
  message: string | null;
  /** Somebody else's music has it. */
  in_use: boolean;
}

export interface LightSettings {
  /** Empty: all you may use. */
  use: UUID[];
  show: "whole" | "sides" | "bands" | "gradient";
  react: "calm" | "energy" | "beat";
  colors: "song" | "own";
  own_colors: string[];
  brightness: number;
  intensity: number;
  rise_ms: number;
  fall_ms: number;
  quiet: boolean;
  /** Null: as the flashing setting says. */
  gentle: boolean | null;
  on_pause: "dim" | "hold" | "restore";
}

export interface LightSession {
  id: UUID;
  started_at: string;
  origin: "person" | "flow";
  device_id: UUID | null;
  follows: "device" | "any";
  state: "playing" | "paused" | "resting" | "waiting";
  basis: "live" | "stored" | "calm" | null;
  lights: { id: UUID; status: "starting" | "on" | "retrying" | "paused" | "resting" | "in_use"; code: string | null; message: string | null }[];
}

export interface LightEnded {
  reason: string;
  at: string;
  put_back: boolean;
}

export interface LightsAnswer {
  enabled: boolean;
  reason: "lights_off" | "recovery" | null;
  lights: Light[];
  settings: LightSettings;
  /** Gentle now (the person's choice, or their flashing setting). */
  gentle: boolean;
  session: LightSession | null;
  ended: LightEnded | null;
}

// --- administrators -------------------------------------------------------------------------------------------------------

export type DeviceStatus = "unchecked" | "ok" | "unreachable" | "refused" | "failing" | "paused";

export interface LightZone {
  id: string;
  name: string;
  targets: string[];
  side: Side;
  band: Band;
}

export interface LightDevice {
  id: UUID;
  name: string;
  kind: LightKind;
  address: string;
  has_credentials: boolean;
  bridge_id: string | null;
  certificate: { fingerprint: string; expires_at: string | null } | null;
  zones: LightZone[];
  max_brightness: number;
  pulse: boolean;
  mode: "live" | "calm";
  gamma: boolean;
  allowed: "admins" | "everyone" | "chosen";
  allowed_users: UUID[];
  enabled: boolean;
  status: DeviceStatus;
  last_error: string | null;
  message: string | null;
  failures: number;
  checked_at: string | null;
  in_use: boolean;
  to_be_put_back: boolean;
  created_at: string;
  updated_at: string;
}

export interface LightTarget {
  id: string;
  name: string;
  kind: "segment" | "light" | "room" | "group" | "part" | string;
  color: boolean;
  leds: number;
}

export interface LightFound {
  name: string;
  model: string;
  identity: string | null;
  updates_per_s: number;
  targets: LightTarget[];
  notes: { code: string; message: string }[];
  suggested_zones: LightZone[];
}

export interface LightProblem {
  code: string;
  message: string;
}

export interface LightLooked {
  ok: boolean;
  found: LightFound | null;
  error: LightProblem | null;
  /** A certificate nobody trusts yet (Home Assistant over https): compare, then send `pem` back. */
  certificate: { fingerprint: string; expires_at: string | null; pem: string } | null;
}

export interface LightPaired {
  state: "press_button" | "paired" | "failed";
  bridge_id: string | null;
  verified: boolean | null;
  pairing: string | null;
  error: LightProblem | null;
  /** A bridge whose certificate Signify didn't sign (`error.code: certificate_unknown`, before any key is asked for): show the
   * bridge id and fingerprint, and send `pem` back with every further pair call once the person says it's theirs. */
  certificate?: { fingerprint: string; expires_at: string | null; pem: string } | null;
}

export interface LightLook {
  kind: LightKind;
  address: string;
  credentials?: string | null;
  pairing?: string | null;
  certificate?: string | null;
  mode?: "live" | "calm" | null;
  gamma?: boolean | null;
}

export interface LightDeviceBody extends Partial<LightLook> {
  name?: string;
  zones?: LightZone[];
  max_brightness?: number;
  pulse?: boolean;
  allowed?: LightDevice["allowed"];
  allowed_users?: UUID[];
  enabled?: boolean;
}
