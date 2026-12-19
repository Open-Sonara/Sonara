import { describe, expect, it } from "vitest";
import { answer } from "./fixtures";
import { habitsOf } from "./habits";
import { heatChart, heatType } from "./heat";
import { stepOf, stepsFor, yearIn, yearsOf } from "./steps";
import { stripOf, stripTicks } from "./strip";
import type { HeatmapAnswer } from "./types";
import { sessionLength, sessionName, sessionTimes, someNames, whereText } from "./words";

const row = (keys: Record<string, string | null>, values: Record<string, number>) => ({
  keys: Object.fromEntries(Object.entries(keys).map(([k, id]) => [k, { id, label: id ?? "Not known", image: null, detail: null }])),
  values: Object.fromEntries(Object.entries(values).map(([k, value]) => [k, { value, previous: null, change: null, percent: null, new: false }])),
  drill: null,
  rank: null,
  rank_change: null,
});

/** A heatmap's answer with other rows. */
function heat(key: "heatmap_hour" | "heatmap_weekday" | "heatmap_hour_weekday", rows: ReturnType<typeof row>[], days?: HeatmapAnswer["days"]): HeatmapAnswer {
  const given = answer(key);
  return { ...given, days: days ?? given.days, answer: { ...given.answer, rows: rows as never } };
}

describe("a heatmap's answer as a chart", () => {
  it("draws hours across and weekdays down, and knows the question behind an empty hour", () => {
    const made = heatChart(answer("heatmap_hour_weekday"), "sunday")!;
    expect(made.type).toBe("heatmap");
    expect(made.data.series.map((s) => s.label)).toEqual(["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]);
    expect(made.data.series[0].points).toHaveLength(24);
    const empty = made.data.series[1].points[3];
    expect(empty).toMatchObject({ value: 0, drill: { all: [{ field: "weekday", op: "eq", value: "1" }, { field: "hour", op: "eq", value: "3" }] } });
    // 20 November to 19 December: five Fridays, four of the others
    expect(made.uneven).toBe("The period has 4 to 5 of each weekday.");
  });

  it("leaves out what the period doesn't have, which isn't nothing", () => {
    const given = answer("heatmap_weekday");
    const made = heatChart({ ...given, days: given.days.filter((d) => d.keys.weekday === "6"), answer: { ...given.answer, rows: given.answer.rows.filter((r) => r.keys.weekday.id === "6") } })!;
    expect(made.type).toBe("column");
    expect(made.data.series[0].points.map((p) => p.value === null)).toEqual([true, true, true, true, true, false, true]);
    expect(made.data.series[0].points[0]).toMatchObject({ missing: "Not in this period", drill: null });
  });

  it("puts years one below the other and months across", () => {
    const given = answer("heatmap_hour_weekday");
    const columns = [{ ...given.answer.columns[0], key: "year", label: "Year", type: "time" as const, grain: "year" as const }, { ...given.answer.columns[1], key: "month_of_year", label: "Month of the year" }, ...given.answer.columns.slice(2)];
    const rows = [row({ year: "2025", month_of_year: "12" }, { listened_ms: 60_000, plays: 1 }), row({ year: "2026", month_of_year: "1" }, { listened_ms: 120_000, plays: 2 })];
    const made = heatChart({ ...given, kind: "years", answer: { ...given.answer, columns, rows: rows as never }, days: [{ keys: { year: "2025", month_of_year: "12" }, days: 31 }, { keys: { year: "2026", month_of_year: "1" }, days: 31 }] })!;
    expect(made.data.series.map((s) => s.label)).toEqual(["2025", "2026"]);
    expect(made.data.series[0].points.map((p) => p.value)).toEqual([...Array<null>(11).fill(null), 60_000]);
    expect(made.data.series[1].points[0].value).toBe(120_000);
  });

  it("counts plays without a time of day, which have no hour", () => {
    const given = answer("heatmap_hour");
    const made = heatChart(heat("heatmap_hour", [...(given.answer.rows as never[]), row({ hour: null }, { listened_ms: 0, plays: 3 })]))!;
    expect(made.without).toBe(3);
    expect(made.data.series[0].points).toHaveLength(24);
  });

  it("has a kind of drawing for every heatmap", () => {
    expect(["hour_weekday", "years", "calendar", "hour", "weekday", "month", "day_of_month"].map(heatType)).toEqual(["heatmap", "heatmap", "calendar", "column", "column", "column", "column"]);
    expect(heatChart(answer("calendar"))!.data.axis).toBe("time");
  });
});

describe("habits", () => {
  const week = (perDay: number[], plays = 20, days = 4) => heat("heatmap_weekday", perDay.map((ms, i) => row({ weekday: String(i + 1) }, { listened_ms: ms * days, plays })), perDay.map((_, i) => ({ keys: { weekday: String(i + 1) }, days })));
  const hours = (perHour: Record<number, number>, plays = 60) => heat("heatmap_hour", Object.entries(perHour).map(([h, ms]) => row({ hour: h }, { listened_ms: ms, plays: plays / Object.keys(perHour).length })));
  const hour = 3_600_000;

  it("says nothing about a few plays", () => {
    const { sentences, why } = habitsOf(hours({ 8: hour }, 12), week([hour, 0, 0, 0, 0, 0, 0], 1));
    expect(sentences).toEqual([]);
    expect(why).toBe("There are 7 plays in this period. Habits need at least 50.");
  });

  it("names the part of the day most of it was in", () => {
    const { sentences } = habitsOf(hours({ 8: hour, 19: hour * 2, 21: hour * 2 }), week(Array(7).fill(hour)));
    expect(sentences).toEqual([expect.objectContaining({ key: "part_of_day", name: "6 PM to midnight", text: "80% of your listening was in the evening, between 6 PM and midnight.", hours: ["18", "19", "20", "21", "22", "23"] })]);
    expect(habitsOf(hours({ 2: hour }), week(Array(7).fill(hour))).sentences[0].text).toBe("100% of your listening was at night, between midnight and 6 AM.");
    expect(habitsOf(hours({ 13: hour }), week(Array(7).fill(hour))).sentences[0].text).toBe("100% of your listening was in the afternoon, between noon and 6 PM.");
  });

  it("compares days of a kind, per day that was there", () => {
    const { sentences } = habitsOf(hours({ 1: hour, 7: hour, 13: hour, 19: hour }), week([hour, hour, hour, hour, hour, hour * 3, hour * 2]));
    expect(sentences.map((s) => s.text)).toEqual(["On Saturdays and Sundays you listened for 2 h 30 min a day, on other days for 1 h.", "Saturdays had the most: 3 h on average, 1 h 10 min on the other days."]);
    expect(sentences[0].weekdays).toEqual(["6", "7"]);
  });

  it("says that nothing stands out rather than making something of it", () => {
    const { sentences, why } = habitsOf(hours({ 1: hour, 7: hour, 13: hour, 19: hour }), week([hour, hour * 1.1, hour, hour, hour * 1.05, hour, hour]));
    expect(sentences).toEqual([]);
    expect(why).toBe("No time of day and no weekday stands out in this period.");
  });

  it("doesn't speak of weekdays a short period hardly has", () => {
    expect(habitsOf(hours({ 1: hour, 7: hour, 13: hour, 19: hour }), week([hour, hour, hour, hour, hour, hour * 9, hour], 20, 2)).sentences).toEqual([]);
  });
});

describe("steps of time", () => {
  it("offers the ones that make a readable chart", () => {
    expect(stepsFor(7)).toEqual(["day"]);
    expect(stepsFor(30)).toEqual(["day", "week"]);
    expect(stepsFor(365)).toEqual(["day", "week", "month", "quarter"]);
    // the server counts at most 1,000 steps at once
    expect(stepsFor(1000)).toEqual(["week", "month", "quarter", "year"]);
    expect(stepsFor(4382)).toEqual(["month", "quarter", "year"]);
    expect(stepOf("week", 30, "day")).toBe("week");
    expect(stepOf("year", 30, "day")).toBe("day");
    expect(stepOf("nonsense", 30, "day")).toBe("day");
  });

  it("shows a calendar of many years a year at a time", () => {
    const span = { from: "2024-12-22", to: "2026-12-19", days: 728 };
    expect(yearsOf(span)).toEqual(["2026", "2025", "2024"]);
    expect(yearIn(span, "2024")).toEqual({ from: "2024-12-22", to: "2024-12-31" });
    expect(yearIn(span, "2025")).toEqual({ from: "2025-01-01", to: "2025-12-31" });
    expect(yearIn(span, "2026")).toEqual({ from: "2026-01-01", to: "2026-12-19" });
    expect(yearsOf({ from: "2025-12-20", to: "2026-12-19", days: 365 })).toEqual([]);
  });
});

describe("a session in words", () => {
  const { items } = answer("sessions");
  const session = { ...items[0], started_at: "2026-12-15T07:04:06Z", ended_at: "2026-12-15T07:41:56Z", day: "2026-12-15", length_ms: 2_270_000, approximate: false };

  it("says when, for how long and what it was played on", () => {
    expect(sessionName(session)).toBe("Session on Tuesday, 15 December 2026");
    expect(sessionTimes(session, "Europe/Berlin")).toBe("8:04 AM to 8:41 AM");
    expect(sessionTimes({ ...session, started_at: "2026-12-15T22:50:00Z", ended_at: "2026-12-15T23:10:00Z" }, "Europe/Berlin")).toBe("11:50 PM to 12:10 AM the next day");
    expect(sessionTimes({ ...session, approximate: true }, "Europe/Berlin")).toBe("About 8:04 AM to 8:41 AM");
    expect(sessionLength(session)).toBe("37 min");
    expect(sessionLength({ ...session, approximate: true })).toBe("at least 37 min");
    expect(whereText(session)).toBe("Phone");
    expect(whereText({ client: null, imported_from: { label: "Last.fm" } })).toBe("Imported from Last.fm");
    expect(whereText({ client: null, imported_from: null })).toBeNull();
  });

  it("names some artists and counts the rest", () => {
    const names = ["Alpha", "Beta", "Gamma"].map((label) => ({ label }));
    expect(someNames(names, 3)).toBe("Alpha, Beta and Gamma");
    expect(someNames(names, 12)).toBe("Alpha, Beta, Gamma and 9 more");
    expect(someNames(names.slice(0, 1), 1)).toBe("Alpha");
  });
});

describe("a session's timeline", () => {
  const { plays } = answer("session");
  const at = (minute: string, more: object = {}) => ({ ...plays[0], started_at: `2026-12-15T07:${minute}Z`, played_ms: 60_000, ...more });

  it("gives every play its place, and none runs into the next one", () => {
    const strip = stripOf([at("04:06"), at("05:00", { played_ms: 600_000 }), at("08:00", { played_ms: null })], [0.2, null], "2026-12-15T07:04:06Z", "2026-12-15T07:10:06Z");
    expect(strip.length).toBe(360_000);
    expect(strip.plays.map(({ from, to, energy, open }) => ({ from, to, energy, open }))).toEqual([
      { from: 0, to: 54_000, energy: 0.2, open: false },
      { from: 54_000, to: 234_000, energy: null, open: false },
      // how long it was heard isn't known: to the end of the session
      { from: 234_000, to: 360_000, energy: null, open: true },
    ]);
  });

  it("writes full minutes under it, as many as there's room for", () => {
    const start = "2026-12-15T07:04:00Z";
    expect(stripTicks(start, 37 * 60_000, 4).map((t) => t / 60_000)).toEqual([6, 16, 26, 36]);
    expect(stripTicks(start, 37 * 60_000, 2).length).toBeLessThanOrEqual(2);
    expect(stripTicks(start, 60_000, 4).length).toBeGreaterThan(0);
  });
});
