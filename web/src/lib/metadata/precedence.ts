import { PRECEDENCE_CATEGORIES, type PrecedenceCategory } from "@/lib/api/types";

export const PRECEDENCE_INFO: Record<PrecedenceCategory, { label: string; description: string }> = {
  authoritative: {
    label: "Verified provider data",
    description: "Details from an online database matched by an exact identifier such as a MusicBrainz ID or ISRC (arrives with MusicBrainz enrichment in Phase 6b).",
  },
  embedded: {
    label: "Your files’ tags",
    description: "What is written inside the audio files themselves (ID3, Vorbis comments, MP4 atoms).",
  },
  enrichment: {
    label: "Provider data matched by search",
    description: "Details from an online database found by searching for the title and artist, so less certain (arrives with MusicBrainz enrichment in Phase 6b).",
  },
  inferred: {
    label: "Guesses",
    description: "Values Sonara works out itself, such as a title or track number taken from the file name.",
  },
};

/** Moves the item at `index` by `delta` places; out-of-range moves return an unchanged copy. */
export function moveItem<T>(list: readonly T[], index: number, delta: number): T[] {
  const next = [...list];
  const target = index + delta;
  if (index < 0 || index >= list.length || target < 0 || target >= list.length || delta === 0) return next;
  const [item] = next.splice(index, 1);
  next.splice(target, 0, item);
  return next;
}

/** Each category exactly once. */
export function isValidPrecedence(list: readonly string[]): list is PrecedenceCategory[] {
  return list.length === PRECEDENCE_CATEGORIES.length && PRECEDENCE_CATEGORIES.every((c) => list.filter((x) => x === c).length === 1);
}

export function samePrecedence(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((x, i) => x === b[i]);
}
