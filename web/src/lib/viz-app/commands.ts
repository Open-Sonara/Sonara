/**
 * Sonara Visualizer (Phase 44): what a workflow tells this device's Visualizer to do. The command comes over Sonara Connect
 * (`components/connect/connect-bridge.tsx`), the page that shows the Visualizer takes it here, and its answer goes back the
 * same way, so the workflow knows what happened (docs/API.md, "Commands to a device's Visualizer").
 *
 * The page that can do it says so while it can:
 *
 *     useEffect(() => onVizCommand((command) => session.obey(command)), [session]);
 *
 * and answers as soon as it is decided, not when the picture is ready. While nobody listens, commands get `unavailable`.
 * What such a command changes is reported to the server with `by: "flow"`: it isn't something a person chose.
 *
 * Framework-free and without the engine: it loads with the app. Desktop-synced (the connect bridge imports it).
 */

export type VizMode = "view" | "immersive" | "ambient";
export type VizCommandPalette = "preset" | "artwork" | "theme" | "custom" | "genre" | "time" | "procedural";
export type VizCommandProfile = "battery" | "minimal" | "low" | "balanced" | "high" | "ultra";

export type VizCommand =
  /** Open it, or change how it is open. Without a preset: what opens when a person opens it. */
  | { action: "start"; mode: VizMode; preset?: string }
  | { action: "stop" }
  | { action: "preset"; preset: string }
  /** Presets take turns from this collection until something else is chosen. */
  | { action: "collection"; collection: string }
  | { action: "next" | "previous" }
  /** The rest holds while it is open; nothing of it is saved. */
  | { action: "palette"; source: VizCommandPalette; colors?: string[]; behavior: "fixed" | "rotate" | "beat" }
  /** 0–1, 0.1–1 and 0.1–2: at least one. The person's own limits still hold. */
  | { action: "look"; intensity?: number; brightness?: number; speed?: number }
  | { action: "quality"; profile: VizCommandProfile };

/**
 * What became of it. `needs_click`: it's open, and full screen waits for a click ("Tap for full screen"). `off`: switched off
 * on this device. `not_open`: there's no picture to change. `unavailable`: this page has no Visualizer.
 */
export type VizCommandResult = "done" | "needs_click" | "off" | "not_open" | "unavailable" | "not_found" | "failed";

/** As it comes over Connect (`{ type: "visualizer", id, by, action, … }`). */
export interface VizCommandMessage {
  type: "visualizer";
  id: string;
  by: "flow";
  action: string;
  [field: string]: unknown;
}

export type VizCommandHandler = (command: VizCommand) => VizCommandResult | Promise<VizCommandResult>;

/** A page that is just being built gets this long to say that it is there. The server waits three seconds in all. */
export const HANDLER_WAIT_MS = 1_500;

const REF = /^(?:builtin:[a-z0-9][a-z0-9_-]{0,39}|preset:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const COLOR = /^#[0-9a-f]{6}$/;
const MODES: readonly unknown[] = ["view", "immersive", "ambient"];
const PALETTES: readonly unknown[] = ["preset", "artwork", "theme", "custom", "genre", "time", "procedural"];
const BEHAVIORS: readonly unknown[] = ["fixed", "rotate", "beat"];
const PROFILES: readonly unknown[] = ["battery", "minimal", "low", "balanced", "high", "ultra"];

const text = (value: unknown, form: RegExp): value is string => typeof value === "string" && form.test(value);
const within = (value: unknown, min: number, max: number): value is number => typeof value === "number" && value >= min && value <= max;

/** The command in a message, or null when it isn't one this version knows. Fields it doesn't know are left out. */
export function parseVizCommand(message: Readonly<Record<string, unknown>>): VizCommand | null {
  const { action } = message;
  switch (action) {
    case "start": {
      const mode = message.mode ?? "view";
      if (!MODES.includes(mode) || (message.preset !== undefined && !text(message.preset, REF))) return null;
      return { action, mode: mode as VizMode, ...(message.preset !== undefined && { preset: message.preset as string }) };
    }
    case "stop":
    case "next":
    case "previous":
      return { action };
    case "preset":
      return text(message.preset, REF) ? { action, preset: message.preset } : null;
    case "collection":
      return text(message.collection, UUID) ? { action, collection: message.collection } : null;
    case "palette": {
      const { source, colors } = message;
      const behavior = message.behavior ?? "fixed";
      if (!PALETTES.includes(source) || !BEHAVIORS.includes(behavior)) return null;
      const list = Array.isArray(colors) ? colors.filter((c): c is string => text(c, COLOR)).slice(0, 6) : [];
      if (source === "custom" && !list.length) return null;
      return { action, source: source as VizCommandPalette, behavior: behavior as "fixed", ...(source === "custom" && { colors: list }) };
    }
    case "look": {
      const look: VizCommand = { action };
      if (within(message.intensity, 0, 1)) look.intensity = message.intensity;
      if (within(message.brightness, 0.1, 1)) look.brightness = message.brightness;
      if (within(message.speed, 0.1, 2)) look.speed = message.speed;
      return Object.keys(look).length > 1 ? look : null;
    }
    case "quality":
      return PROFILES.includes(message.profile) ? { action, profile: message.profile as VizCommandProfile } : null;
    default:
      return null;
  }
}

let handler: VizCommandHandler | null = null;
const arrivals = new Set<() => void>();

/** Take the commands for this device from now on. Returns how to stop; a newer one stays. */
export function onVizCommand(next: VizCommandHandler): () => void {
  handler = next;
  for (const arrived of [...arrivals]) arrived();
  return () => {
    if (handler === next) handler = null;
  };
}

function listening(waitMs: number): Promise<VizCommandHandler | null> {
  if (handler) return Promise.resolve(handler);
  return new Promise((resolve) => {
    const settle = () => {
      clearTimeout(timer);
      arrivals.delete(settle);
      resolve(handler);
    };
    const timer = setTimeout(settle, waitMs);
    arrivals.add(settle);
  });
}

/** Do what a message says, if somebody here can. Never throws: this runs beside the player. */
export async function runVizCommand(message: VizCommandMessage, waitMs = HANDLER_WAIT_MS): Promise<VizCommandResult> {
  try {
    const command = parseVizCommand(message);
    if (!command) return "unavailable"; // something a newer server knows
    const obey = await listening(waitMs);
    return obey ? await obey(command) : "unavailable";
  } catch {
    return "failed";
  }
}
