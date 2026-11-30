import type { ComponentCapability, ModuleActionResult } from "@/lib/api/types";
import { deviceWords, inDesktopApp } from "@/lib/desktop/bridge";

/**
 * The custom component bridge (MODULES.md "The bridge"), the parts that don't need React: which messages are
 * accepted, what each request may do, the rate limit, navigation rules and the per-component storage. A component
 * runs in a frame with `sandbox="allow-scripts"` (an opaque origin, no network); everything it can reach goes
 * through here, checked against the capabilities `GET /modules/extensions` gave this person.
 */

export const BRIDGE_PROTOCOL = 1;

/** A message from a component: a flat object with `sonara: 1` and a `type`. */
export interface BridgeMessage {
  sonara: 1;
  type: string;
  id?: unknown;
  method?: unknown;
  params?: unknown;
  height?: unknown;
}

/**
 * Only messages from this component's own frame (`event.source` is its window) with `sonara: 1` and a string `type`.
 * Everything else, including look-alikes from other frames or the page itself, is ignored.
 */
export function bridgeMessage(event: { source: unknown; data: unknown }, frame: Window | null | undefined): BridgeMessage | null {
  if (!frame || event.source !== frame) return null;
  const data = event.data;
  if (!data || typeof data !== "object" || Array.isArray(data)) return null;
  const message = data as Record<string, unknown>;
  if (message.sonara !== 1 || typeof message.type !== "string" || message.type.length > 40) return null;
  return message as unknown as BridgeMessage;
}

export class BridgeError extends Error {
  constructor(
    readonly code: "not_allowed" | "rate_limited" | "invalid" | "quota" | "unknown_method" | "failed",
    message: string,
  ) {
    super(message);
  }
}

/** About `limit` requests per `windowMs` per frame (a sliding window); the rest are answered with an error. */
export class RateLimiter {
  private times: number[] = [];
  constructor(
    private readonly limit = 30,
    private readonly windowMs = 1000,
  ) {}
  allow(now: number): boolean {
    this.times = this.times.filter((t) => now - t < this.windowMs);
    if (this.times.length >= this.limit) return false;
    this.times.push(now);
    return true;
  }
}

/** A Sonara page a component may open: a path starting with "/" (not "//", no backslashes or control characters). */
export function navigablePath(path: unknown): string | null {
  if (typeof path !== "string" || path.length === 0 || path.length > 500) return null;
  if (!path.startsWith("/") || path.startsWith("//")) return null;
  if (path.includes("\\")) return null;
  for (let i = 0; i < path.length; i += 1) {
    const c = path.charCodeAt(i);
    if (c < 32 || c === 127) return null;
  }
  return path;
}

/** The height an embed asks for, clamped to 40–1200 px (null when it isn't a number). */
export function clampHeight(height: unknown): number | null {
  if (typeof height !== "number" || !Number.isFinite(height)) return null;
  return Math.round(Math.min(1200, Math.max(40, height)));
}

// --- storage ------------------------------------------------------------------------------------------------------

export const STORAGE_VALUE_LIMIT = 4 * 1024;
export const STORAGE_TOTAL_LIMIT = 64 * 1024;
const KEY_PATTERN = /^[A-Za-z0-9_.:-]{1,100}$/;

interface KeyValueStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

/**
 * Small values a component keeps for the person, in localStorage under one key per user, module and component:
 * each value as JSON of at most 4 KB, all of them together at most 64 KB (`quota` otherwise).
 */
export class ComponentStorage {
  readonly key: string;
  constructor(
    private readonly store: KeyValueStore,
    userId: string,
    moduleId: string,
    componentId: string,
  ) {
    this.key = `sonara.component.${userId}.${moduleId}.${componentId}`;
  }

  private read(): Record<string, string> {
    try {
      const value = JSON.parse(this.store.getItem(this.key) ?? "{}") as unknown;
      return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, string>) : {};
    } catch {
      return {};
    }
  }

  private static checkKey(key: unknown): string {
    if (typeof key !== "string" || !KEY_PATTERN.test(key)) throw new BridgeError("invalid", "A storage key is 1–100 letters, digits or _ . : -");
    return key;
  }

  get(key: unknown): unknown {
    const raw = this.read()[ComponentStorage.checkKey(key)];
    if (raw === undefined) return null;
    try {
      return JSON.parse(raw) as unknown;
    } catch {
      return null;
    }
  }

  set(key: unknown, value: unknown): void {
    const name = ComponentStorage.checkKey(key);
    let json: string | undefined;
    try {
      json = JSON.stringify(value);
    } catch {
      json = undefined;
    }
    if (json === undefined) throw new BridgeError("invalid", "Only JSON values can be stored.");
    if (new Blob([json]).size > STORAGE_VALUE_LIMIT) throw new BridgeError("quota", "A stored value can be at most 4 KB.");
    const all = { ...this.read(), [name]: json };
    const serialized = JSON.stringify(all);
    if (new Blob([serialized]).size > STORAGE_TOTAL_LIMIT) throw new BridgeError("quota", "A component can keep at most 64 KB.");
    try {
      this.store.setItem(this.key, serialized);
    } catch {
      throw new BridgeError("quota", `${deviceWords(inDesktopApp()).Software}'s storage is full.`);
    }
  }

  remove(key: unknown): void {
    const name = ComponentStorage.checkKey(key);
    const all = this.read();
    if (!(name in all)) return;
    delete all[name];
    if (Object.keys(all).length === 0) this.store.removeItem(this.key);
    else this.store.setItem(this.key, JSON.stringify(all));
  }
}

// --- requests -----------------------------------------------------------------------------------------------------

/** The capability each request method needs. */
export const METHOD_CAPABILITY: Record<string, ComponentCapability> = {
  "playback.play": "playback.control",
  "playback.pause": "playback.control",
  "playback.toggle": "playback.control",
  "playback.next": "playback.control",
  "playback.previous": "playback.control",
  "playback.seek": "playback.control",
  navigate: "navigate",
  "action.run": "module.actions",
  "storage.get": "storage",
  "storage.set": "storage",
  "storage.remove": "storage",
};

export interface BridgeDeps {
  capabilities: readonly string[];
  playback: {
    play(): void;
    pause(): void;
    toggle(): void;
    next(): void;
    previous(): void;
    /** Seconds. */
    seek(seconds: number): void;
  };
  navigate(path: string): void;
  runAction(action: string, value: string | null): Promise<ModuleActionResult>;
  storage: Pick<ComponentStorage, "get" | "set" | "remove">;
}

const ACTION = /^[a-z0-9][a-z0-9_.-]{0,39}$/;

/** Runs one request after checking its capability; throws a BridgeError with the code the component receives. */
export async function handleRequest(method: unknown, params: unknown, deps: BridgeDeps): Promise<unknown> {
  if (typeof method !== "string" || !(method in METHOD_CAPABILITY)) throw new BridgeError("unknown_method", "Sonara doesn't know that request.");
  const capability = METHOD_CAPABILITY[method];
  if (!deps.capabilities.includes(capability)) throw new BridgeError("not_allowed", `This component may not use ${capability}.`);
  const p = params && typeof params === "object" && !Array.isArray(params) ? (params as Record<string, unknown>) : {};
  switch (method) {
    case "playback.play":
      deps.playback.play();
      return null;
    case "playback.pause":
      deps.playback.pause();
      return null;
    case "playback.toggle":
      deps.playback.toggle();
      return null;
    case "playback.next":
      deps.playback.next();
      return null;
    case "playback.previous":
      deps.playback.previous();
      return null;
    case "playback.seek": {
      const ms = p.position_ms;
      if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) throw new BridgeError("invalid", "position_ms is a number of milliseconds.");
      deps.playback.seek(ms / 1000);
      return null;
    }
    case "navigate": {
      const path = navigablePath(p.path);
      if (!path) throw new BridgeError("invalid", "path is a Sonara path starting with a single /.");
      deps.navigate(path);
      return null;
    }
    case "action.run": {
      if (typeof p.action !== "string" || !ACTION.test(p.action)) throw new BridgeError("invalid", "action is one of the module's page actions.");
      if (p.value !== undefined && p.value !== null && (typeof p.value !== "string" || p.value.length > 2000)) throw new BridgeError("invalid", "value is text of at most 2000 characters.");
      try {
        const result = await deps.runAction(p.action, typeof p.value === "string" ? p.value : null);
        return { message: result.message, blocks: result.blocks };
      } catch (error) {
        throw new BridgeError("failed", error instanceof Error && error.message ? error.message : "The action failed.");
      }
    }
    case "storage.get":
      return deps.storage.get(p.key);
    case "storage.set":
      deps.storage.set(p.key, p.value);
      return null;
    case "storage.remove":
      deps.storage.remove(p.key);
      return null;
  }
  throw new BridgeError("unknown_method", "Sonara doesn't know that request.");
}

/** The answer to a request, as posted back to the frame. */
export function responseFor(id: unknown, outcome: { ok: true; result: unknown } | { ok: false; error: BridgeError | Error }): Record<string, unknown> {
  if (outcome.ok) return { sonara: 1, type: "response", id, ok: true, result: outcome.result ?? null };
  const code = outcome.error instanceof BridgeError ? outcome.error.code : "failed";
  return { sonara: 1, type: "response", id, ok: false, error: { code, message: outcome.error.message || "Refused." } };
}

// --- what components receive --------------------------------------------------------------------------------------

export interface PlaybackTrackPayload {
  id: string;
  title: string;
  artists: string[];
  album: string | null;
  duration_ms: number;
  /**
   * The artwork as an image Blob (about 600 px, fetched by Sonara) in the first `playback` message for each track,
   * or null when there is none; `undefined` in the messages in between, so the image isn't sent every second.
   */
  artwork: Blob | null | undefined;
}

export interface PlaybackPayload {
  track: PlaybackTrackPayload | null;
  position_ms: number;
  playing: boolean;
}

/** Whether a component of this target gets pointer positions (seek bars only) and may resize (embeds only). */
export const targetRules = {
  pointer: (target: string) => target === "seek_bar",
  resize: (target: string) => target === "embed",
  visual: (target: string) => target !== "embed",
};
