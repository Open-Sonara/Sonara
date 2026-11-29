import { describe, expect, it } from "vitest";
import { describeCron, nextRuns, parseCron } from "./cron";

const spec = (expr: string) => {
  const r = parseCron(expr);
  if (!r.ok) throw new Error(r.error);
  return r.spec;
};
const iso = (dates: Date[]) => dates.map((d) => d.toISOString());

describe("parseCron", () => {
  it("parses lists, ranges, steps, names and macros", () => {
    expect(spec("*/15 * * * *").minutes).toEqual([0, 15, 30, 45]);
    expect(spec("0 8-10 * * *").hours).toEqual([8, 9, 10]);
    expect(spec("0 0 * jan,mar mon-fri").months).toEqual([1, 3]);
    expect(spec("0 0 * * mon-fri").weekdays).toEqual([1, 2, 3, 4, 5]);
    expect(spec("0 0 * * 7").weekdays).toEqual([0]);
    expect(spec("5/20 * * * *").minutes).toEqual([5, 25, 45]);
    expect(spec("@daily")).toMatchObject({ minutes: [0], hours: [0] });
  });

  it("explains mistakes", () => {
    expect(parseCron("")).toMatchObject({ ok: false });
    expect(parseCron("* * *")).toMatchObject({ ok: false, error: expect.stringMatching(/5 fields/) });
    expect(parseCron("61 * * * *")).toMatchObject({ ok: false, error: expect.stringMatching(/minute/) });
    expect(parseCron("0 10-8 * * *")).toMatchObject({ ok: false, error: expect.stringMatching(/backwards/) });
    expect(parseCron("*/0 * * * *")).toMatchObject({ ok: false, error: expect.stringMatching(/step/) });
  });
});

describe("nextRuns", () => {
  const from = new Date("2026-03-02T09:17:00Z"); // a Monday

  it("finds the next times in UTC", () => {
    expect(iso(nextRuns(spec("*/15 * * * *"), from, 3))).toEqual(["2026-03-02T09:30:00.000Z", "2026-03-02T09:45:00.000Z", "2026-03-02T10:00:00.000Z"]);
    expect(iso(nextRuns(spec("0 8 * * 1"), from, 2))).toEqual(["2026-03-09T08:00:00.000Z", "2026-03-16T08:00:00.000Z"]);
    expect(iso(nextRuns(spec("0 0 1 * *"), from, 2))).toEqual(["2026-04-01T00:00:00.000Z", "2026-05-01T00:00:00.000Z"]);
  });

  it("matches day of month OR weekday when both are restricted", () => {
    // The 15th, or any Friday.
    expect(iso(nextRuns(spec("0 12 15 * fri"), from, 3))).toEqual(["2026-03-06T12:00:00.000Z", "2026-03-13T12:00:00.000Z", "2026-03-15T12:00:00.000Z"]);
  });

  it("works in another time zone", () => {
    // 08:00 in New York is 13:00 UTC in March after the DST change (8 March 2026), 13:00 → 12:00.
    const runs = iso(nextRuns(spec("0 8 * * *"), new Date("2026-03-06T20:00:00Z"), 3, "America/New_York"));
    expect(runs).toEqual(["2026-03-07T13:00:00.000Z", "2026-03-08T12:00:00.000Z", "2026-03-09T12:00:00.000Z"]);
  });

  it("gives up on dates that never happen", () => {
    expect(nextRuns(spec("0 0 30 2 *"), from, 1)).toEqual([]);
  });
});

describe("describeCron", () => {
  it("reads common expressions", () => {
    expect(describeCron(spec("*/15 * * * *"))).toBe("Every 15 minutes");
    expect(describeCron(spec("0 * * * *"))).toBe("Every hour");
    expect(describeCron(spec("30 8 * * 1,5"))).toBe("At 08:30 on Monday and Friday");
    expect(describeCron(spec("0 0 1 1 *"))).toBe("At 00:00 on day 1 of the month in January");
  });
});
