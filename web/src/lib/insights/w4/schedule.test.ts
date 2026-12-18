import { describe, expect, it } from "vitest";
import { nextTimes, scheduleOf, scheduleProblems, scheduleText, timeText } from "./schedule";
import type { ReportSchedule } from "./types";

const s = (over: Partial<ReportSchedule>): ReportSchedule => ({ mode: "daily", ...over });
const FROM = new Date("2026-12-18T12:00:00Z");
const next = (schedule: ReportSchedule, zone = "UTC", from = FROM, count = 3) => nextTimes(schedule, zone, from, count).map((d) => d.toISOString().slice(0, 16));

describe("a report's schedule", () => {
  it.each([
    [s({ time: "06:30" }), "Every day at 06:30"],
    [s({ mode: "weekly", days: ["thu", "mon"] }), "Every Monday and Thursday at 07:00"],
    [s({ mode: "weekly", days: ["mon", "tue", "wed", "thu", "fri"] }), "Every day from Monday to Friday at 07:00"],
    [s({ mode: "monthly", day_of_month: 1, time: "06:00", timezone: "Europe/Berlin" }), "On day 1 of every month at 06:00 (Europe/Berlin)"],
    [s({ mode: "monthly", day_of_month: 31 }), "On the last day of every month at 07:00"],
    [s({ mode: "quarterly", month_of_quarter: 2, day_of_month: 5 }), "Every quarter, on day 5 of its second month, at 07:00"],
    [s({ mode: "yearly", month: 2, day_of_month: 28 }), "Every year on 28 February at 07:00"],
    [s({ mode: "cron", cron: "30 8 * * 1,5" }), "At 08:30 on Monday and Friday"],
  ])("reads in plain words", (schedule, text) => expect(scheduleText(schedule)).toBe(text));

  it("holds only what its mode uses", () => {
    expect(scheduleOf(s({ mode: "monthly", days: ["mon"], cron: "x", timezone: null }))).toEqual({ mode: "monthly", time: "07:00", day_of_month: 1 });
  });

  it("says what has to be chosen again", () => {
    expect(scheduleProblems(s({ time: "" }))).toHaveProperty("time");
    expect(scheduleProblems(s({ mode: "weekly", days: [] }))).toEqual({ days: "Choose at least one day." });
    expect(scheduleProblems(s({ mode: "yearly", month: 2, day_of_month: 30 }))).toEqual({ day_of_month: "February has no day 30." });
    expect(scheduleProblems(s({ mode: "yearly", month: 2, day_of_month: 29 }))).toEqual({});
    expect(scheduleProblems(s({ mode: "cron", cron: "*/5 * * * *" })).cron).toMatch(/once an hour/);
    expect(scheduleProblems(s({ timezone: "Nowhere/Town" }))).toHaveProperty("timezone");
  });

  it("knows its next three times", () => {
    expect(next(s({ mode: "weekly", days: ["mon"], time: "07:00" }))).toEqual(["2026-12-21T07:00", "2026-12-28T07:00", "2027-01-04T07:00"]);
    expect(next(s({ mode: "monthly", day_of_month: 31, time: "06:00" }), "UTC", new Date("2027-01-31T07:00:00Z"))).toEqual(["2027-02-28T06:00", "2027-03-31T06:00", "2027-04-30T06:00"]);
    expect(next(s({ mode: "quarterly", month_of_quarter: 1, day_of_month: 1, time: "06:00" }))).toEqual(["2027-01-01T06:00", "2027-04-01T06:00", "2027-07-01T06:00"]);
    expect(next(s({ mode: "yearly", month: 2, day_of_month: 29, time: "06:00" }))).toEqual(["2027-02-28T06:00", "2028-02-29T06:00", "2029-02-28T06:00"]);
    expect(next(s({ mode: "cron", cron: "0 6 * * 1" }))).toEqual(["2026-12-21T06:00", "2026-12-28T06:00", "2027-01-04T06:00"]);
    expect(next(s({ mode: "weekly", days: [] }))).toEqual([]);
  });

  it("goes by the clock of its zone, also when that jumps", () => {
    // Today's time is over in Tokyo already, and not in New York
    expect(next(s({ time: "08:00" }), "Asia/Tokyo", FROM, 1)).toEqual(["2026-12-18T23:00"]);
    expect(next(s({ time: "08:00" }), "America/New_York", FROM, 1)).toEqual(["2026-12-18T13:00"]);
    expect(next(s({ time: "08:00", timezone: "Asia/Tokyo" }), "America/New_York", FROM, 1)).toEqual(["2026-12-18T23:00"]);
    // Berlin skips 02:30 on 28 March 2027 and has it twice on 31 October
    expect(next(s({ time: "02:30" }), "Europe/Berlin", new Date("2027-03-27T12:00:00Z"), 2)).toEqual(["2027-03-28T01:30", "2027-03-29T00:30"]);
    expect(next(s({ time: "02:30" }), "Europe/Berlin", new Date("2027-10-30T12:00:00Z"), 2)).toEqual(["2027-10-31T00:30", "2027-11-01T01:30"]);
    expect(timeText("2026-12-21T06:00:00Z", "Europe/Berlin", "en-US")).toMatch(/^Monday, December 21, 2026 at 7:00.AM$/);
  });
});
