/**
 * Sonara Insights (Phase 43), W1: what the history page adds to its address and its questions: the words that are looked for,
 * the two choices that stand beside them, and which plays removing one of them names.
 * Not desktop-synced; no `next/*` imports.
 */
import { allOf, isCondition, partsOf } from "../filters";
import type { FilterNode } from "../types";
import type { HistorySelection, PlayedRecording } from "./types";

/** The server looks for six words at most. */
export const MOST_WORDS = 6;
const LONGEST = 200;

export interface Words {
  /** What is asked for. */
  text: string;
  /** Words that are left out. */
  left: number;
}

export function wordsOf(typed: string): Words {
  const all = typed.trim().slice(0, LONGEST).split(/\s+/).filter(Boolean);
  return { text: all.slice(0, MOST_WORDS).join(" "), left: Math.max(0, all.length - MOST_WORDS) };
}

/** What a filter says about one field: its one value, null for nothing, "several" for everything else. */
export function pickedOf(filter: FilterNode | null, field: string): string | null {
  const about = partsOf(filter).filter((p) => isCondition(p) && p.field === field);
  if (about.length === 0) return null;
  const [only] = about;
  return about.length === 1 && isCondition(only) && only.op === "eq" && typeof only.value === "string" ? only.value : "several";
}

/** The filter with this value for the field in place of what it said about it. */
export function withPicked(filter: FilterNode | null, field: string, value: string | null): FilterNode | null {
  const others = partsOf(filter).filter((p) => !(isCondition(p) && p.field === field));
  return allOf(value === null ? others : [...others, { field, op: "eq", value }]);
}

/** One play, in the terms deleting history knows: its recording at that moment. Where only the day is known, the plays of
 *  that recording on that day: the server says how many that are before anything goes. */
export function selectionOf(play: Pick<PlayedRecording, "key" | "started_at" | "day" | "time_precision">): HistorySelection {
  if (play.time_precision === "day") return { recordings: [play.key], first_day: play.day, last_day: play.day };
  return { recordings: [play.key], since: play.started_at, until: new Date(Date.parse(play.started_at) + 1).toISOString() };
}
