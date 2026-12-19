/**
 * Sonara Insights (Phase 43): "Data quality", what is known about somebody's plays and whether the numbers made from them are
 * right: what a check says about what it found, and how much was known in each month.
 * Not desktop-synced; no `next/*` imports.
 */
import { formatDay, formatHour } from "@/lib/stats/stats";
import type { ChartData } from "../chart";
import { filterText, timeText } from "../filters";
import type { KnownField, NumbersCheck } from "./types";
import { plural, writeValue } from "./words";

export const DATA_QUALITY = "/insights/settings/data";

/** What needs looking at first, what is fine last; otherwise in the server's order. */
const ORDER: Record<NumbersCheck["state"], number> = { found: 0, repaired: 1, unchecked: 2, good: 3 };

export const sortedChecks = (checks: readonly NumbersCheck[]): NumbersCheck[] => [...checks].sort((a, b) => ORDER[a.state] - ORDER[b.state]);

/** The answer to "are my numbers right?" in a sentence or two. */
export function checksText(checks: readonly NumbersCheck[]): string {
  const count = (state: NumbersCheck["state"]) => checks.filter((c) => c.state === state).length;
  const [found, repaired, unchecked] = [count("found"), count("repaired"), count("unchecked")];
  if (unchecked === checks.length) return "Your numbers haven’t been checked yet.";
  const said: string[] = [];
  if (found) said.push(`${found} of ${plural(checks.length, "check")} found something to look at.`);
  if (repaired) said.push(`${found ? repaired : `${repaired} of ${plural(checks.length, "check")}`} found something wrong and put it right.`);
  if (!found && !repaired) said.push(unchecked ? "Nothing wrong was found so far." : `All ${checks.length} checks are fine.`);
  if (unchecked) said.push(`${unchecked} ${unchecked === 1 ? "hasn’t" : "haven’t"} run yet.`);
  return said.join(" ");
}

/** Which days, months or hours it is about, one short text each. */
export function foundParts({ details }: Pick<NumbersCheck, "details">): string[] {
  const { days = [], months = [], hours = [], why = {}, median_ms, most_ms } = details;
  return [
    ...days.map((d) => formatDay(d)),
    ...months.map((m) => timeText(m, "month")),
    ...hours.map((h) => `${formatDay(h.day)}, ${formatHour(h.hour)}: ${plural(h.plays, "play")}`),
    ...Object.entries(why).map(([reason, n]) => `${plural(n, "play")} ${reason}`),
    ...(median_ms !== undefined && most_ms !== undefined ? [`Off by ${writeValue(median_ms, "ms")} in the middle of all of them, ${writeValue(most_ms, "ms")} at most`] : []),
  ];
}

/** The plays themselves, over all years; null when there is nothing to open, or it doesn't fit into an address. */
export function foundHref({ drill }: Pick<NumbersCheck, "drill">): string | null {
  const text = drill && filterText(drill);
  return text ? `/insights/history?${new URLSearchParams({ period: "lifetime", filter: text })}` : null;
}

/** All fields: how many of the plays say it. Names the month a field was first known in, because older plays can't. */
export function knownData(fields: readonly KnownField[]): ChartData {
  return {
    axis: "category",
    unit: "plays",
    valueLabel: "Plays where it is known",
    pointLabel: "What is known",
    series: [
      {
        key: "known",
        label: "Plays where it is known",
        points: fields.map((f) => ({
          key: f.key,
          label: f.label,
          value: f.known,
          max: f.total,
          note: f.known === 0 ? "Not known of any play" : f.known < f.total && f.since ? `First known in ${timeText(f.since.slice(0, 7), "month")}` : undefined,
          drill: f.key,
        })),
      },
    ],
  };
}

/** The field whose months are shown first: one that isn't known of every play says more than one that always is. */
export const telling = (fields: readonly KnownField[]): KnownField | undefined => fields.find((f) => f.known > 0 && f.known < f.total) ?? fields[0];

/** One field, month by month. A month without plays has no share. */
export function knownByMonth(field: KnownField): ChartData {
  return {
    axis: "time",
    bucket: "month",
    unit: "percent",
    valueLabel: "Share of plays",
    pointLabel: "Month",
    missingLabel: "No plays",
    series: [
      {
        key: field.key,
        label: field.label,
        points: field.months.map((m) => ({
          key: m.month.slice(0, 7),
          label: "",
          value: m.total > 0 ? (100 * m.known) / m.total : null,
          note: `${m.known.toLocaleString("en-US")} of ${plural(m.total, "play")}`,
        })),
      },
    ],
  };
}
