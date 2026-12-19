/**
 * Sonara Insights (Phase 43), W1: what the pages about listening say in words: values with their units, what became of a
 * number, when a play or a session was, and what the codes of a play are called. Not desktop-synced; no `next/*` imports.
 */
import { formatCount, formatDay, formatListening } from "@/lib/stats/stats";
import { localDayOf } from "@/lib/timemachine/sessions";
import { changeOf, changeText, countUnit, formatValue, saysUnit } from "../chart";
import type { DatasetInfo, FilterNode, Period, ResultValue, Unit } from "../types";
import type { ListeningSession, Outcome, PlayedRecording } from "./types";

export const UNKNOWN = "Not known";

/** "31", "12 h 5 min", "37%", "3 days". What is counted isn't repeated where the label says it. */
export function valueText(value: ResultValue["value"] | undefined, unit: Unit | null, key = "", label = ""): string {
  if (typeof value !== "number") return value ? String(value) : UNKNOWN;
  const counted = countUnit(unit, key);
  return formatValue(value, counted, { noun: !saysUnit(label, counted) });
}

export interface ChangeWords {
  direction: "up" | "down" | "same" | "new";
  /** "Up 12%", "Down 3 points", "No change", "New". */
  text: string;
  /** "from 10 h". */
  from: string | null;
}

/** What became of a number since the earlier period; null when nothing is compared, or nothing is known of one side. */
export function changeWords(value: ResultValue, unit: Unit, key = ""): ChangeWords | null {
  if (typeof value.value !== "number" || typeof value.previous !== "number") return null;
  const counted = countUnit(unit, key);
  const change = changeOf(value.value, value.previous);
  if (change.direction === "unknown") return null;
  const moved = change.direction === "up" || change.direction === "down";
  // The server decides whether there's enough for a percentage: it has none where there isn't.
  return { direction: change.direction, text: changeText(change, counted, typeof value.percent === "number"), from: moved ? `from ${formatValue(value.previous, counted, { noun: false })}` : null };
}

export const plays = (n: number) => `${formatCount(n)} ${n === 1 ? "play" : "plays"}`;
export const days = (n: number) => `${formatCount(n)} ${n === 1 ? "day" : "days"}`;
export const tracks = (n: number) => `${formatCount(n)} ${n === 1 ? "track" : "tracks"}`;

/** A list in words: "Alpha, Beta and Gamma". */
export function listed(names: readonly string[]): string {
  if (names.length < 2) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/** A period's name within a sentence: "this month", "summer 2026"; months keep their capital. */
export const within = (label: string) => label.replace(/^(This|Last|The|Today|Yesterday|All|Year|Week|Quarter|Spring|Summer|Autumn|Winter)\b/, (word) => word.toLowerCase());

// --- a play -------------------------------------------------------------------------------------------------------------

/** Songs in minutes and seconds: "3:05". */
export function clock(ms: number): string {
  const total = Math.round(ms / 1000);
  const [h, m, s] = [Math.floor(total / 3600), Math.floor((total % 3600) / 60), total % 60];
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}

/** What a code is called, as the data itself names it ("source_kind": "mix" is "Mix"); the code where it has no name. */
export function codeLabel(dataset: DatasetInfo | null | undefined, field: string, code: string | null): string | null {
  if (!code) return null;
  const values = dataset?.dimensions.find((d) => d.key === field)?.values ?? [];
  return (values.length ? values : (dataset?.fields.find((f) => f.key === field)?.values ?? [])).find((v) => v.id === code)?.label ?? code;
}

/** "8:04 AM" as a clock in the zone shows it: written like the hours of the charts beside it ("8 AM – 9 AM"). */
export function timeOfDay(iso: string, timeZone: string): string {
  const written = (zone: string) => new Intl.DateTimeFormat("en-US", { timeZone: zone, hour: "numeric", minute: "2-digit" }).format(new Date(iso)).replace("\u202f", " ");
  try {
    return written(timeZone);
  } catch {
    return written("UTC");
  }
}

/** "14:05", or that only the day is known. */
export function playTime(play: Pick<PlayedRecording, "started_at" | "time_precision">, timeZone: string): string {
  return play.time_precision === "day" ? "Time not known" : timeOfDay(play.started_at, timeZone);
}

/** "Heard 2:10 of 3:20". Null when the length of the play isn't known. */
export function heardText(play: Pick<PlayedRecording, "played_ms" | "duration_ms">): string | null {
  if (play.played_ms === null) return null;
  return play.duration_ms ? `Heard ${clock(play.played_ms)} of ${clock(play.duration_ms)}` : `Heard ${clock(play.played_ms)}`;
}

/** Said where the server's list of names isn't there yet. */
export const OUTCOMES: Record<Outcome, string> = { completed: "Heard to the end", partial: "Partly heard", skipped: "Skipped", continued: "Went on elsewhere" };

// --- a session ----------------------------------------------------------------------------------------------------------

/** "2:05 PM to 4:40 PM", with the day it ended on when that's another one. */
export function sessionTimes(session: Pick<ListeningSession, "started_at" | "ended_at" | "day" | "approximate">, timeZone: string): string {
  const [start, end] = [timeOfDay(session.started_at, timeZone), timeOfDay(session.ended_at, timeZone)];
  const until = localDayOf(session.ended_at, timeZone) === session.day ? end : `${end} the next day`;
  return `${session.approximate ? "About " : ""}${start} to ${until}`;
}

/** "Thursday, 17 December 2026". */
export function dayText(day: string, { weekday = true, year = true }: { weekday?: boolean; year?: boolean } = {}): string {
  const at = new Date(`${day}T00:00:00Z`);
  if (Number.isNaN(at.getTime())) return formatDay(day);
  return new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "numeric", month: "long", ...(year ? { year: "numeric" } : {}), ...(weekday ? { weekday: "long" } : {}) }).format(at);
}

/** A period, a comparison and a filter as an address has them. */
export function addressOf(period: Period | null, filter: FilterNode | null = null, more: Record<string, string> = {}): string {
  const out = new URLSearchParams(more);
  if (period) {
    if ("preset" in period) out.set("period", period.preset);
    else if ("spec" in period) out.set("period", period.spec);
    else {
      out.set("from", period.from);
      out.set("to", period.to);
    }
  }
  if (filter) out.set("filter", JSON.stringify(filter));
  const text = out.toString();
  return text ? `?${text}` : "";
}

/** "Session on Tuesday 15 December 2026". */
export const sessionName = (session: Pick<ListeningSession, "day">) => `Session on ${dayText(session.day)}`;

/** How long a session went on; its end isn't known exactly where plays don't say how long they were. */
export const sessionLength = (session: Pick<ListeningSession, "length_ms" | "approximate">) => `${session.approximate ? "at least " : ""}${formatListening(session.length_ms)}`;

/** "Alpha, Beta, Gamma and 3 more". */
export function someNames(names: readonly { label: string }[], different: number | null): string {
  const rest = (different ?? 0) - names.length;
  return rest > 0 ? `${names.map((n) => n.label).join(", ")} and ${formatCount(rest)} more` : listed(names.map((n) => n.label));
}

/** Why a session can't be opened or compared. */
export const SUMMARIZED_SESSION = "Its single plays aren’t kept any more, only how many there were and how long it went on.";

/** What a play looked like: "Phone", "iTunes import". */
export function whereText(of: { client: { label: string } | null; imported_from: { label: string } | null }): string | null {
  return of.client?.label ?? (of.imported_from ? `Imported from ${of.imported_from.label}` : null);
}
