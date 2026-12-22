/**
 * Sonara Visualizer (Phase 44), U2: collections in words and the changes the editor makes, without React. A collection is
 * presets that take turns: in an order, switching at a moment, with a transition; it can be the rotation (what plays when
 * nothing else was chosen) and play by itself on some devices or with some themes.
 * Not desktop-synced; no `next/*` imports.
 */
import type { CollectionConfig, CollectionItem, CollectionOrder, CollectionSwitchOn, DeviceType, VizCollection } from "./types";

export const ORDERS: readonly CollectionOrder[] = ["sequential", "random", "weighted"];
export const ORDER_WORDS: Record<CollectionOrder, { label: string; help: string }> = {
  sequential: { label: "In order", help: "One after the other, as they are listed here." },
  random: { label: "Shuffled", help: "In a new order each time; every preset comes up as often." },
  weighted: { label: "Shuffled, by weight", help: "Presets with more weight come up more often." },
};

export const SWITCHES: readonly CollectionSwitchOn[] = ["track", "time", "beat", "quiet"];
export const SWITCH_WORDS: Record<CollectionSwitchOn, { label: string; help: string }> = {
  track: { label: "With every song", help: "The next preset starts with the next song." },
  time: { label: "After a while", help: "After the time set here, also in the middle of a song." },
  beat: { label: "After a number of beats", help: "Counted with the music. Songs Sonara hasn’t analyzed change with the song instead." },
  quiet: { label: "At a quiet moment", help: "At the first quiet part after the time set here. Songs Sonara hasn’t analyzed change with the song instead." },
};

export const SECONDS = { min: 10, max: 3600 } as const;
export const BEATS = { min: 4, max: 1024 } as const;
export const WEIGHT = { min: 1, max: 10 } as const;
export const MAX_ITEMS = 200;
export const MAX_TRANSITION_S = 10;

export const DEVICE_TYPE_WORDS: Record<DeviceType, string> = {
  browser: "Browsers",
  desktop: "Desktop app",
  mobile: "Phones",
  tablet: "Tablets",
  tv: "TVs",
  speaker: "Speakers",
  other: "Other devices",
};

/** "45 s", "5 min", "1 h 30 min". */
export function durationWords(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  const minutes = Math.floor(s / 60);
  const rest = s % 60;
  if (minutes < 60) return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return minutes % 60 ? `${hours} h ${minutes % 60} min` : `${hours} h`;
}

/** When it switches, in a few words: "with every song", "every 5 min", "every 64 beats". */
export function switchWords(on: CollectionConfig["switch"]): string {
  switch (on.on) {
    case "track":
      return "changes with every song";
    case "time":
      return `changes every ${durationWords(on.seconds)}`;
    case "beat":
      return `changes every ${on.beats} beats`;
    case "quiet":
      return `changes at a quiet moment after ${durationWords(on.seconds)}`;
  }
}

/** The line under a collection's name. */
export function collectionSummary(collection: Pick<VizCollection, "count" | "order" | "switch">): string {
  const count = collection.count === 1 ? "1 preset" : `${collection.count} presets`;
  return [count, ORDER_WORDS[collection.order].label.toLowerCase(), switchWords(collection.switch)].join(" · ");
}

const IN_TEXT: Record<DeviceType, string> = {
  browser: "browsers",
  desktop: "the desktop app",
  mobile: "phones",
  tablet: "tablets",
  tv: "TVs",
  speaker: "speakers",
  other: "other devices",
};

/** "a", "a and b", "a, b and c" (or "or"). */
export function listWords(words: readonly string[], last = "and"): string {
  return words.length < 2 ? (words[0] ?? "") : `${words.slice(0, -1).join(", ")} ${last} ${words.at(-1)}`;
}

/** Where it plays by itself, in words; null when only when somebody chooses it. */
export function placesWords(collection: Pick<VizCollection, "rotation" | "devices" | "device_types" | "themes">, themeName: (id: string) => string = (id) => id): string | null {
  const parts: string[] = [];
  if (collection.device_types.length) parts.push(`on ${listWords(collection.device_types.map((t) => IN_TEXT[t] ?? t))}`);
  if (collection.devices.length) parts.push(collection.devices.length === 1 ? "on one of your devices" : `on ${collection.devices.length} of your devices`);
  if (collection.themes.length) parts.push(`with ${listWords(collection.themes.map((t) => (t === "default" ? "Sonara’s own look" : themeName(t))), "or")}`);
  if (!parts.length) return collection.rotation ? "Plays when nothing else was chosen" : null;
  return `Plays by itself ${parts.join(", ")}`;
}

/** The list with one item moved to another place. */
export function moved<T>(items: readonly T[], from: number, to: number): T[] {
  if (from === to || from < 0 || from >= items.length) return [...items];
  const list = [...items];
  const [item] = list.splice(from, 1);
  list.splice(Math.max(0, Math.min(list.length, to)), 0, item);
  return list;
}

/** Adds presets that aren't in it yet, at the end, up to the limit. */
export function withPresets(items: readonly CollectionItem[], refs: readonly string[]): CollectionItem[] {
  const have = new Set(items.map((i) => i.ref));
  const added = refs.filter((ref) => !have.has(ref) && (have.add(ref), true)).map((ref) => ({ ref, weight: 1 }));
  return [...items, ...added].slice(0, MAX_ITEMS);
}

export const clamp = (value: number, min: number, max: number) => (Number.isFinite(value) ? Math.max(min, Math.min(max, Math.round(value))) : min);

/** The config as the server takes it: weights and numbers within their limits, each preset once. */
export function cleanConfig(config: CollectionConfig): CollectionConfig {
  const seen = new Set<string>();
  const items = config.items.filter((i) => !seen.has(i.ref) && (seen.add(i.ref), true)).map((i) => ({ ref: i.ref, weight: clamp(i.weight, WEIGHT.min, WEIGHT.max) }));
  return {
    ...config,
    items: items.slice(0, MAX_ITEMS),
    switch: { on: config.switch.on, seconds: clamp(config.switch.seconds, SECONDS.min, SECONDS.max), beats: clamp(config.switch.beats, BEATS.min, BEATS.max) },
    transition: config.transition ? { type: config.transition.type, duration: Math.max(0, Math.min(MAX_TRANSITION_S, Math.round(config.transition.duration * 10) / 10)) } : null,
  };
}

/** Whether two configs say the same (to know whether there is something to save). */
export function sameConfig(a: CollectionConfig, b: CollectionConfig): boolean {
  return JSON.stringify(cleanConfig(a)) === JSON.stringify(cleanConfig(b));
}
