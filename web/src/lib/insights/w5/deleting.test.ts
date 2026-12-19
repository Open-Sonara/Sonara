import { describe, expect, it } from "vitest";
import type { InsightsRetention } from "../settings";
import { askedPlays, choiceInAddress, deletePlaysHref, goneFacts, goneText, type HistoryDeletion, limitsOf, localTime, momentIn, NO_CHOICE, partsOf, type PlayChoice, type RetentionFound, shortened, takenBy, withTimes } from "./deleting";

const A = "8507c08c-d274-3274-878f-b97302e42cf8";
const B = "9a8d857d-befb-cf2c-3092-05177f2a5a8c";
const choice = (changes: Partial<PlayChoice> = {}): PlayChoice => ({ ...NO_CHOICE, ...changes });
const address = (href: string) => new URL(href, "http://localhost").searchParams;

describe("a moment in somebody's time zone", () => {
  it("is the moment their clock shows it", () => {
    expect(momentIn("2026-03-02T19:30", "Europe/Berlin").toISOString()).toBe("2026-03-02T18:30:00.000Z");
    expect(momentIn("2026-07-02T19:30", "Europe/Berlin").toISOString()).toBe("2026-07-02T17:30:00.000Z");
    expect(momentIn("2026-01-01T00:00", "Pacific/Auckland").toISOString()).toBe("2025-12-31T11:00:00.000Z");
    expect(momentIn("2026-01-01T00:00", "UTC").toISOString()).toBe("2026-01-01T00:00:00.000Z");
  });
  it("keeps apart the hours around a change of the clocks", () => {
    expect(momentIn("2026-03-29T01:59", "Europe/Berlin").toISOString()).toBe("2026-03-29T00:59:00.000Z");
    expect(momentIn("2026-03-29T03:00", "Europe/Berlin").toISOString()).toBe("2026-03-29T01:00:00.000Z");
  });
  it("goes back to what the clock shows", () => {
    expect(localTime("2026-03-02T18:30:00Z", "Europe/Berlin")).toBe("2026-03-02T19:30");
    expect(localTime("2025-12-31T11:00:00Z", "Pacific/Auckland")).toBe("2026-01-01T00:00");
  });
});

describe("what is asked", () => {
  it("is nothing while nothing is chosen: the server would take it for everything", () => {
    expect(askedPlays(NO_CHOICE, "UTC")).toEqual({ selection: null, problems: {} });
  });
  it("has whole days as they are, and times as moments", () => {
    expect(askedPlays(choice({ from: "2026-03-01", to: "2026-03-04", artists: [A] }), "Europe/Berlin").selection).toEqual({ first_day: "2026-03-01", last_day: "2026-03-04", artists: [A] });
    expect(askedPlays(choice({ exact: true, from: "2026-03-01T20:00", to: "2026-03-01T22:00" }), "Europe/Berlin").selection).toEqual({ since: "2026-03-01T19:00:00.000Z", until: "2026-03-01T21:00:00.000Z" });
  });
  it("is nothing with days that can't be right: without them it would be more", () => {
    expect(askedPlays(choice({ from: "2026-03-04", to: "2026-03-01", artists: [A] }), "UTC")).toEqual({ selection: null, problems: { to: "The last day is before the first." } });
    expect(askedPlays(choice({ from: "0026-03-04", artists: [A] }), "UTC").selection).toBeNull();
    expect(askedPlays(choice({ exact: true, from: "2026-03-01T20:00", to: "2026-03-01T20:00" }), "UTC").problems).toHaveProperty("to");
  });
  it("means the same plays when times are asked for, and back", () => {
    const days = choice({ from: "2026-02-28", to: "2026-02-28", devices: ["d:x"] });
    const times = withTimes(days, true);
    expect(times).toMatchObject({ exact: true, from: "2026-02-28T00:00", to: "2026-03-01T00:00", devices: ["d:x"] });
    expect(withTimes(times, false)).toEqual(days);
    expect(withTimes(choice({ exact: true, to: "2026-03-01T13:00" }), false).to).toBe("2026-03-01");
  });
});

describe("the chooser's address", () => {
  it("says what is chosen, and is read again", () => {
    const href = deletePlaysHref({ first_day: "2026-03-01", last_day: "2026-03-04", artists: [A, B], devices: ["l:Küche & Bad"], clients: ["subsonic:DSub"], sources: ["native"] });
    expect(href).toMatch(/^\/settings\/privacy\?.*#choose-plays$/);
    expect(choiceInAddress(address(href), "UTC")).toEqual(choice({ from: "2026-03-01", to: "2026-03-04", artists: [A, B], devices: ["l:Küche & Bad"], clients: ["subsonic:DSub"], sources: ["native"] }));
    expect(choiceInAddress(address(deletePlaysHref({ since: "2026-03-01T19:00:00Z" })), "Europe/Berlin")).toEqual(choice({ exact: true, from: "2026-03-01T20:00" }));
    expect(deletePlaysHref()).toBe("/settings/privacy#choose-plays");
  });
  it("is nothing when a part of it can't be read", () => {
    for (const query of ["artist=nobody&from=2026-03-01", "from=yesterday", "since=soon", "from=2026-03-01&since=2026-03-01T00:00:00Z", "device=kitchen", "source=spotify", ""]) expect(choiceInAddress(new URLSearchParams(query), "UTC"), query).toBeNull();
    expect(choiceInAddress(new URLSearchParams(Array.from({ length: 51 }, (_, i) => ["session", `${A.slice(0, -2)}${String(i + 10)}`])), "UTC")).toBeNull();
  });
});

const found = (changes: Partial<HistoryDeletion> = {}): HistoryDeletion => ({
  preview: true,
  events: 4,
  plays: 4,
  listened_ms: 720_000,
  recordings: 2,
  first_day: "2026-03-01",
  last_day: "2026-03-04",
  summarized: 0,
  imported_totals: 0,
  also: [],
  stays: [],
  backups: "",
  downloaded_files: "",
  ...changes,
});

describe("what goes, in words", () => {
  it("names the number", () => {
    expect(goneText(found())).toBe("4 plays");
    expect(goneText(found({ events: 1 }))).toBe("1 play");
    expect(goneText(found({ events: 1234, imported_totals: 1 }))).toBe("1,234 plays and 1 imported play count");
    expect(goneText(found({ events: 0, imported_totals: 2 }))).toBe("2 imported play counts");
  });
  it("says how long, what and when, as far as it's known", () => {
    expect(goneFacts(found())).toEqual(["12 min of listening, 2 songs · Mar 1, 2026 to Mar 4, 2026"]);
    expect(goneFacts(found({ recordings: null, listened_ms: 0, last_day: "2026-03-01", summarized: 4 }))).toEqual(["Mar 1, 2026", "All of them are older and only kept as sums per day."]);
    expect(goneFacts(found({ plays: 3, summarized: 1 }))).toContain("1 was too short to count in your statistics.");
    expect(goneFacts(found({ events: 1, plays: 0 }))).toContain("It was too short to count in your statistics.");
    expect(goneFacts(found({ events: 0, plays: 0, first_day: null, last_day: null }))).toEqual([]);
  });
});

const limits = (changes: Partial<InsightsRetention> = {}): InsightsRetention => ({ play_details: null, raw_plays: null, report_runs: null, sessions: null, offers: 180, exports: 7, metrics: 730, acquisition: 730, transfers: null, ...changes });
const rule = (key: keyof InsightsRetention, count: number | null): RetentionFound => ({ key, label: key, days: 1, after: [], stays: "", before: "2026-01-01", count, people: null, text: "" });

describe("limits before they're saved", () => {
  it("are shorter where something is kept for less time than before", () => {
    expect(shortened(limits(), limits({ raw_plays: 400, offers: 90, exports: 30 }))).toEqual(["raw_plays", "offers"]);
    expect(shortened(limits({ raw_plays: 400 }), limits({ raw_plays: 800 }))).toEqual([]);
    expect(shortened(limits({ raw_plays: 400 }), limits())).toEqual([]);
  });
  it("are asked about without those that are kept for good, which the answer then has the saved limit for", () => {
    expect(limitsOf(limits())).toEqual({ offers: 180, exports: 7, metrics: 730, acquisition: 730 });
    const preview = { items: [rule("raw_plays", 12), rule("offers", 0), rule("metrics", 3), rule("acquisition", null)], last_run: null };
    expect(takenBy(preview, limits()).map((i) => i.key)).toEqual(["metrics", "acquisition"]);
    expect(takenBy(preview, limits({ raw_plays: 400 })).map((i) => i.key)).toEqual(["raw_plays", "metrics", "acquisition"]);
  });
  it("say what ends as a list, as long as the sentence is the one that's known", () => {
    const one = { ...rule("raw_plays", 3), after: ["the list", "the order, too"], stays: "Totals stay." };
    expect(partsOf({ ...one, text: "3 plays would be summarized. These things no longer work for that time: the list, the order, too. Totals stay." })).toEqual({ goes: "3 plays would be summarized.", after: one.after, stays: "Totals stay." });
    expect(partsOf({ ...one, text: "Three plays go." })).toEqual({ goes: "Three plays go.", after: [], stays: "" });
  });
});
