import type { RuleCondition, RuleGroup, SearchChip, SearchInterpretation } from "@/lib/api/types";
import type { PlaybackContext } from "@/lib/player/types";

/** Minutes east of UTC, as the API expects (`Date#getTimezoneOffset` is minutes *west*). */
export function tzOffsetMinutes(date: Date = new Date()): number {
  const offset = -date.getTimezoneOffset();
  return offset === 0 ? 0 : offset; // avoid -0
}

/**
 * Covers for a mix card: four different covers make a 2×2 mosaic; with fewer
 * distinct covers the first one is shown on its own (repeating one cover in
 * a grid looks broken).
 */
export function mosaicUrls(urls: (string | null | undefined)[]): string[] {
  const distinct = [...new Set(urls.filter((u): u is string => Boolean(u)))];
  return distinct.length >= 4 ? distinct.slice(0, 4) : distinct.slice(0, 1);
}

// ---------------------------------------------------------------------------
// Radio

export type RadioKind = "track" | "artist";

export function radioContext(kind: RadioKind, seedId: string): PlaybackContext {
  return { type: "radio", id: `${kind}:${seedId}` };
}

export function parseRadioContext(context: PlaybackContext | null | undefined): { kind: RadioKind; seed: string } | null {
  if (!context || context.type !== "radio" || !context.id) return null;
  const [kind, seed] = context.id.split(":");
  if ((kind !== "track" && kind !== "artist") || !seed) return null;
  return { kind, seed };
}

/** How many tracks are left after the current one. */
export function remainingAfter(index: number, length: number): number {
  return index < 0 ? length : Math.max(0, length - 1 - index);
}

export const RADIO_LOOKAHEAD = 5;

/** Fetch more for a radio station once it is within a few tracks of the end, unless a fetch is running or it ran dry. */
export function shouldExtendRadio(state: { context: PlaybackContext | null; index: number; length: number; pending: boolean; exhausted: boolean }): boolean {
  if (!parseRadioContext(state.context) || state.pending || state.exhausted || state.length === 0) return false;
  return remainingAfter(state.index, state.length) <= RADIO_LOOKAHEAD;
}

/** Tracks from a radio response that aren't queued yet. */
export function newRadioTracks<T extends { id: string }>(fetched: T[], queuedIds: Iterable<string>): T[] {
  const queued = new Set(queuedIds);
  const out: T[] = [];
  for (const t of fetched) {
    if (!queued.has(t.id)) {
      queued.add(t.id);
      out.push(t);
    }
  }
  return out;
}

/** The ids to send as `exclude` (the API takes up to 500; the most recent matter most). */
export function excludeIds(queuedIds: string[], max = 400): string[] {
  const unique = [...new Set(queuedIds)];
  return unique.length > max ? unique.slice(unique.length - max) : unique;
}

// ---------------------------------------------------------------------------
// Phrase search

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** The query without a chip's words (case-insensitive, whole words), with spacing tidied. */
export function queryWithoutChip(query: string, chip: Pick<SearchChip, "words">): string {
  const words = chip.words.trim();
  if (!words) return query.trim();
  const pattern = new RegExp(`(^|\\s)${words.split(/\s+/).map(escape).join("\\s+")}(?=\\s|$)`, "i");
  return query.replace(pattern, " ").replace(/\s+/g, " ").trim();
}

/** The smart playlist rules a phrase search stands for: every chip, plus the leftover words on title, artist or album. */
export function smartRulesFromSearch(interpretation: Pick<SearchInterpretation, "chips" | "text">): RuleGroup {
  const rules: (RuleCondition | RuleGroup)[] = interpretation.chips.map((c) => ({ ...c.condition }));
  const text = interpretation.text.trim();
  if (text) {
    rules.push({
      match: "any",
      rules: [
        { field: "title", op: "contains", value: text },
        { field: "artist", op: "contains", value: text },
        { field: "album", op: "contains", value: text },
      ],
    });
  }
  return { match: "all", rules };
}

/** Link to the smart playlist builder prefilled from a search. */
export function smartPlaylistHref(query: string, interpretation: Pick<SearchInterpretation, "chips" | "text">): string {
  const params = new URLSearchParams({ name: query.trim().slice(0, 200), rules: JSON.stringify(smartRulesFromSearch(interpretation)) });
  return `/smart-playlists/new?${params.toString()}`;
}

/** Parses the `rules` parameter back, or null when it isn't a rule tree. */
export function parseRulesParam(value: string | null): RuleGroup | null {
  if (!value) return null;
  try {
    const parsed = JSON.parse(value) as RuleGroup;
    return parsed && (parsed.match === "all" || parsed.match === "any") && Array.isArray(parsed.rules) ? parsed : null;
  } catch {
    return null;
  }
}
