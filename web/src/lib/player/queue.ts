import type { PlaybackContext, PlaySource, PlaySourceKind, QueueEntry, Track } from "./types";

let uidCounter = 0;

export function createUid(): string {
  uidCounter += 1;
  const random =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().slice(0, 8)
      : Math.random().toString(36).slice(2, 10);
  return `q${uidCounter.toString(36)}-${random}`;
}

export function toEntries(tracks: Track[], source?: PlaySource | null): QueueEntry[] {
  return tracks.map((track) => ({ uid: createUid(), track, ...(source ? { source } : {}) }));
}

/** The entries with what put them there (Phase 43): "a mix", "a radio station"… Reported with each play. */
export function withSource<T extends object>(entries: readonly T[], kind: PlaySourceKind, ref?: string): (T & { source: PlaySource })[] {
  const source: PlaySource = ref ? { kind, ref: ref.slice(0, 96) } : { kind };
  return entries.map((entry) => ({ ...entry, source }));
}

/** Contexts that say by themselves what a play was started from. */
const CONTEXT_SOURCES: Record<string, PlaySourceKind> = {
  mix: "mix",
  radio: "radio",
  search: "search",
  blend: "blend",
  timemachine: "time_machine",
  history: "history",
};

/** The source a context stands for; null when it only names a list that can be played from anywhere (an album). */
export function sourceOfContext(context: PlaybackContext | null | undefined): PlaySource | null {
  const kind = context ? CONTEXT_SOURCES[context.type] : undefined;
  if (!context || !kind) return null;
  return (kind === "mix" || kind === "radio") && context.id ? { kind, ref: context.id.slice(0, 96) } : { kind };
}

/** Fisher–Yates shuffle returning a new array. */
export function shuffled<T>(items: readonly T[], random: () => number = Math.random): T[] {
  const result = items.slice();
  for (let i = result.length - 1; i > 0; i -= 1) {
    const j = Math.floor(random() * (i + 1));
    [result[i], result[j]] = [result[j], result[i]];
  }
  return result;
}

/** Moves an element, returning a new array. Out-of-range indices return a copy. */
export function moveItem<T>(items: readonly T[], from: number, to: number): T[] {
  const result = items.slice();
  if (from < 0 || from >= result.length || to < 0 || to >= result.length || from === to) return result;
  const [item] = result.splice(from, 1);
  result.splice(to, 0, item);
  return result;
}

/** Index of the current entry after moving `from` → `to`. */
export function indexAfterMove(current: number, from: number, to: number): number {
  if (current === from) return to;
  if (from < current && to >= current) return current - 1;
  if (from > current && to <= current) return current + 1;
  return current;
}
