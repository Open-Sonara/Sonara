/**
 * Sonara Visualizer (Phase 44): which preset the player's picture shows, as pure rules the session follows.
 *
 * 1. A preset the person chose holds as long as they said (`keep_choice`: this song, this session, always).
 * 2. A workflow's choice holds until the next song.
 * 3. Otherwise the server decides once per song (`POST /pick`: rules, collections placed on this device, rotation, the
 *    device's default, the start preset, the theme, the last one used, Sonara's default).
 * 4. Without an answer (offline, an error) the same order on this device: device default, start preset, theme, last one
 *    used, the server's default, Sonara's own.
 * Nothing chosen automatically is something this device can't take: a preset that stopped three times here, one with
 * strong flashing nobody allowed here, or a kind the person switched off.
 * Not desktop-synced; no `next/*` imports.
 */
import type { ResolvedCollection, ResolvedItem } from "./player-api";
import type { VizCause } from "./player";
import type { PresetRef, VizSettings } from "./types";

export interface Held {
  ref: PresetRef;
  cause: "person" | "flow";
  /** The song it was chosen on. */
  trackId: string | null;
  scope: VizSettings["keep_choice"];
}

/** Whether a choice still counts now that `trackId` plays. "always" is saved as the start preset, so it holds too. */
export function holds(held: Held | null, trackId: string | null): boolean {
  if (!held) return false;
  if (held.cause === "flow") return held.trackId === trackId;
  return held.scope !== "song" || held.trackId === trackId;
}

export interface Fallbacks {
  device?: PresetRef | null;
  start?: PresetRef | null;
  theme?: PresetRef | null;
  last?: PresetRef | null;
  server?: PresetRef | null;
}

/** Sonara's own default, also without a server. */
export const SONARA_DEFAULT: PresetRef = "builtin:aurora";

/** What shows without an answer from the server, best first, each once. */
export function fallbackRefs(f: Fallbacks): PresetRef[] {
  const list = [f.device, f.start, f.theme, f.last, f.server, SONARA_DEFAULT].filter((r): r is PresetRef => typeof r === "string" && r.length > 0);
  return [...new Set(list)];
}

export interface Facts {
  flashing: "none" | "mild" | "strong";
  category: string;
}

export interface Allowed {
  /** Stopped three times on this device. */
  problematic(ref: PresetRef): boolean;
  /** Somebody accepted the warning about strong effects on this device. */
  strongAllowed: boolean;
  disabledCategories: readonly string[];
}

export type Refusal = "problematic" | "strong" | "category";

/**
 * Why a preset may not start like this, or null when it may. A person's own choice skips the kind they switched off
 * (they chose it) and asks before strong flashing instead of refusing; it still isn't started blindly after three stops
 * (the picture offers "Try again" for that).
 */
export function refusal(ref: PresetRef, facts: Facts, cause: VizCause, allowed: Allowed): Refusal | null {
  if (cause !== "person" && allowed.problematic(ref)) return "problematic";
  if (facts.flashing === "strong" && !allowed.strongAllowed) return "strong";
  if (cause !== "person" && allowed.disabledCategories.includes(facts.category)) return "category";
  return null;
}

/** The sentence when a preset that would have started didn't. */
export function refusalText(name: string, why: Refusal): string {
  switch (why) {
    case "problematic":
      return `${name} stopped three times on this device, so it doesn’t start by itself any more.`;
    case "strong":
      return `${name} has strong flashing effects, which nobody allowed on this device.`;
    default:
      return `${name} is of a kind you switched off.`;
  }
}

// --- taking turns in a collection ---------------------------------------------------------------------------------

export interface TurnFacts {
  /** A new song started. */
  trackChanged: boolean;
  /** Seconds since the last switch. */
  elapsed: number;
  /** Beats counted since the last switch, or null without an analysis that has beats. */
  beats: number | null;
  /** A quiet part began just now, or null without an analysis that knows sections. */
  quietBegan: boolean | null;
}

/**
 * Presets of a collection taking turns: in order, at random or by weight; with every song, after some time, after a
 * number of beats or at the first quiet part after some time. Beats and quiet parts need an analysis: without one it
 * switches with the next song. Only items this device can draw and may start take part.
 */
export class Rotation {
  readonly items: ResolvedItem[];
  private index = -1;
  private readonly history: number[] = [];

  constructor(
    readonly collection: ResolvedCollection,
    usable: (item: ResolvedItem) => boolean,
    private readonly random: () => number = Math.random,
  ) {
    this.items = collection.items.filter(usable);
  }

  get empty(): boolean {
    return this.items.length === 0;
  }

  current(): ResolvedItem | null {
    return this.items[this.index] ?? null;
  }

  /** The next one by the collection's order; never the same twice in a row when there are two. */
  advance(): ResolvedItem | null {
    const { items } = this;
    if (!items.length) return null;
    if (this.index >= 0) this.history.push(this.index);
    if (this.history.length > 50) this.history.shift();
    const order = this.collection.order;
    if (order === "sequential" || items.length === 1) this.index = (this.index + 1) % items.length;
    else {
      const others = items.map((item, i) => ({ item, i })).filter(({ i }) => i !== this.index);
      const weights = others.map(({ item }) => (order === "weighted" ? Math.max(1, item.weight) : 1));
      let roll = this.random() * weights.reduce((a, b) => a + b, 0);
      let pick = others[others.length - 1].i;
      for (let k = 0; k < others.length; k += 1) {
        roll -= weights[k];
        if (roll < 0) {
          pick = others[k].i;
          break;
        }
      }
      this.index = pick;
    }
    return this.current();
  }

  /** The one shown before. */
  back(): ResolvedItem | null {
    const before = this.history.pop();
    if (before === undefined) {
      if (!this.items.length) return null;
      this.index = (this.index - 1 + this.items.length) % this.items.length;
    } else this.index = before;
    return this.current();
  }

  /** Whether it's time for the next one. */
  due(facts: TurnFacts): boolean {
    const rule = this.collection.switch;
    switch (rule.on) {
      case "time":
        return facts.elapsed >= (rule.seconds ?? 300);
      case "beat":
        return facts.beats === null ? facts.trackChanged : facts.beats >= (rule.beats ?? 64);
      case "quiet":
        return facts.quietBegan === null ? facts.trackChanged : facts.quietBegan && facts.elapsed >= (rule.seconds ?? 0);
      default:
        return facts.trackChanged;
    }
  }
}
