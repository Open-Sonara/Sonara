/**
 * Sonara Insights (Phase 43), W1: what the hours and weekdays say, in sentences. A sentence is written only where there are
 * enough plays and the difference is large; otherwise the page says that nothing stands out. Never a reason, a mood or an
 * advice: only what was played when.
 * Not desktop-synced; no `next/*` imports.
 */
import { formatCount, weekdayName } from "@/lib/stats/stats";
import { formatValue } from "../chart";
import type { ResultRow } from "../types";
import type { HeatmapAnswer } from "./types";

/** Fewer plays than this say nothing about habits. */
export const ENOUGH_PLAYS = 50;
/** A weekday has to be in the period this often. */
const ENOUGH_DAYS = 3;
/** This much more than on the other days counts as a difference. */
const CLEARLY = 1.5;
/** A part of the day has to have this share of the listening. */
const MOST = 0.4;

export interface Habit {
  key: "part_of_day" | "weekday" | "weekend";
  text: string;
  /** What its plays are called: "Tuesdays". */
  name: string;
  /** Which plays it is about. */
  hours?: string[];
  weekdays?: string[];
}

export interface Habits {
  sentences: Habit[];
  /** Why there are none. */
  why: string | null;
}

const PARTS = [
  { name: "in the morning", from: 6, to: 12, hours: ["6 AM", "noon"] },
  { name: "in the afternoon", from: 12, to: 18, hours: ["Noon", "6 PM"] },
  { name: "in the evening", from: 18, to: 24, hours: ["6 PM", "midnight"] },
  { name: "at night", from: 0, to: 6, hours: ["Midnight", "6 AM"] },
] as const;

const heard = (row: ResultRow) => Number(row.values.listened_ms?.value) || 0;

export function habitsOf(hours: HeatmapAnswer, weekdays: HeatmapAnswer): Habits {
  const timed = hours.answer.rows.filter((r) => r.keys.hour?.id != null);
  const played = weekdays.answer.rows.reduce((n, r) => n + (Number(r.values.plays?.value) || 0), 0);
  if (played < ENOUGH_PLAYS) return { sentences: [], why: `There are ${formatCount(played)} plays in this period. Habits need at least ${ENOUGH_PLAYS}.` };
  const sentences: Habit[] = [];

  const all = timed.reduce((n, r) => n + heard(r), 0);
  const timedPlays = timed.reduce((n, r) => n + (Number(r.values.plays?.value) || 0), 0);
  if (all > 0 && timedPlays >= ENOUGH_PLAYS) {
    const parts = PARTS.map((p) => ({ ...p, ms: timed.filter((r) => Number(r.keys.hour.id) >= p.from && Number(r.keys.hour.id) < p.to).reduce((n, r) => n + heard(r), 0) })).sort((a, b) => b.ms - a.ms);
    const [top, next] = parts;
    if (top.ms / all >= MOST && top.ms >= next.ms * 1.25) {
      const hoursOf = Array.from({ length: top.to - top.from }, (_, i) => String(top.from + i));
      const share = Math.round((100 * top.ms) / all);
      sentences.push({ key: "part_of_day", name: top.hours.join(" to "), text: `${share}% of your listening was ${top.name}, between ${top.hours.join(" and ").toLowerCase().replace(/ (am|pm)/g, (half) => half.toUpperCase())}.`, hours: hoursOf });
    }
  }

  const days = new Map(weekdays.days.map((d) => [d.keys.weekday, d.days]));
  const each = weekdays.answer.rows.flatMap((r) => {
    const id = r.keys.weekday?.id;
    const n = id ? days.get(id) : undefined;
    return id && n ? [{ id, days: n, ms: heard(r) }] : [];
  });
  const mean = (list: typeof each) => {
    const n = list.reduce((sum, d) => sum + d.days, 0);
    return n ? list.reduce((sum, d) => sum + d.ms, 0) / n : 0;
  };
  const time = (ms: number) => formatValue(ms, "ms");
  if (each.length === 7 && each.every((d) => d.days >= ENOUGH_DAYS)) {
    const [end, week] = [each.filter((d) => Number(d.id) >= 6), each.filter((d) => Number(d.id) < 6)];
    const [onEnd, onWeek] = [mean(end), mean(week)];
    const weekendMore = onEnd >= onWeek * CLEARLY && onEnd > 0;
    if (weekendMore || (onWeek >= onEnd * CLEARLY && onWeek > 0))
      sentences.push({
        key: "weekend",
        name: weekendMore ? "Saturdays and Sundays" : "Monday to Friday",
        text: weekendMore ? `On Saturdays and Sundays you listened for ${time(onEnd)} a day, on other days for ${time(onWeek)}.` : `From Monday to Friday you listened for ${time(onWeek)} a day, on Saturdays and Sundays for ${time(onEnd)}.`,
        weekdays: weekendMore ? ["6", "7"] : ["1", "2", "3", "4", "5"],
      });
    const [top, second] = [...each].sort((a, b) => b.ms / b.days - a.ms / a.days);
    const others = mean(each.filter((d) => d !== top));
    if (top.ms / top.days >= others * CLEARLY && top.ms / top.days >= (second.ms / second.days) * 1.15)
      sentences.push({ key: "weekday", name: `${weekdayName(Number(top.id))}s`, text: `${weekdayName(Number(top.id))}s had the most: ${time(top.ms / top.days)} on average, ${time(others)} on the other days.`, weekdays: [top.id] });
  }
  return { sentences, why: sentences.length ? null : "No time of day and no weekday stands out in this period." };
}
