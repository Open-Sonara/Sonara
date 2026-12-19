import { describe, expect, it } from "vitest";
import { insightsResult, metricColumn, dimensionColumn, row, span } from "../fixtures";
import ANSWERS from "./answers.json";
import { askQuery } from "./api";
import { barsData, drawable, linesData, TOO_FEW } from "./graphs";
import { comparedHref, inLibrary, libraryHref, oneHref, search } from "./links";
import { cellText, columnsFor, leadText, placeText, rankedRows, shareMetric, underText } from "./rankings";
import { keyName, monthsText, musicShifts, namedCoverage, shiftCounts, soundAsk, soundText, unknownTraits } from "./taste";
import type { Ranking, TasteEvolution, TasteProfile } from "./types";
import { agoText, coverageText, daysText, heardText, inDays, inText, lengthText, listed, playsAndTime, plural, said, shareText, spanName, UNKNOWN, valueText } from "./words";

const answer = <T>(key: keyof typeof ANSWERS) => structuredClone(ANSWERS[key]) as unknown as T;

describe("words", () => {
  it("counts in the singular and the plural", () => {
    expect([plural(0, "play"), plural(1, "play"), plural(1234, "play"), plural(2, "entry", "entries")]).toEqual(["0 plays", "1 play", "1,234 plays", "2 entries"]);
  });
  it("lists names", () => {
    expect([listed([]), listed(["Nena"]), listed(["Nena", "Falco"]), listed(["Nena", "Falco", "Ideal"])]).toEqual(["", "Nena", "Nena and Falco", "Nena, Falco and Ideal"]);
  });
  it("keeps the percent sign with its number", () => {
    expect(said("84.1 % of your plays, 3 % before")).toBe("84.1% of your plays, 3% before");
  });
  it("keeps names written from right to left apart from the sentence around them", () => {
    expect(inText("فيروز")).toBe("\u2068فيروز\u2069");
    expect(inText("Björk")).toBe("Björk");
  });
  it.each([
    [{ kind: "lifetime", label: "All time" }, ""],
    [{ kind: "rolling", label: "Last 30 days" }, "in the last 30 days"],
    [{ kind: "month", label: "This month" }, "this month"],
    [{ kind: "year", label: "Last year" }, "last year"],
    [{ kind: "year", label: "2015" }, "in 2015"],
    [{ kind: "quarter", label: "Quarter 2 of 2016" }, "in Quarter 2 of 2016"],
    [{ kind: "custom", label: "1 May to 3 May 2024", from: "2024-05-01", end: "2024-05-03" }, "from May 1, 2024 to May 3, 2024"],
    [{ kind: "day", label: "3 May 2024", from: "2024-05-03", end: "2024-05-03" }, "on May 3, 2024"],
  ])("puts the days %o into a sentence", (days, text) => {
    expect(inDays(span(days))).toBe(text);
  });
  it("writes days without a name like every other day, and keeps names", () => {
    expect(spanName(span({ label: "23 June 2026 to 20 September 2026", from: "2026-06-23", end: "2026-09-20" }))).toBe("Jun 23, 2026 to Sep 20, 2026");
    expect(spanName(span({ label: "2026" }))).toBe("2026");
  });
  it("says how long ago and how long", () => {
    expect([0, 1, 59, 61, 400, 800].map(agoText)).toEqual(["today", "yesterday", "59 days ago", "2 months ago", "13 months ago", "2 years ago"]);
    expect([lengthText(1), lengthText(90), lengthText(4000)]).toEqual(["1 day", "2 months", "10 years"]);
  });
  it("writes days from one to another, and one day alone", () => {
    expect([daysText("2026-10-01", "2026-12-31"), daysText("2026-10-01", "2026-10-01"), daysText("2026-10-01", null)]).toEqual(["Oct 1, 2026 to Dec 31, 2026", "Oct 1, 2026", "Oct 1, 2026"]);
  });
  it("leaves the time out when nobody knows it", () => {
    expect([playsAndTime(12, 2_880_000), playsAndTime(1, 0)]).toEqual(["12 plays, 48 min", "1 play"]);
  });
  it("says what isn't known instead of 0", () => {
    expect([valueText(null, "count"), valueText(undefined, "percent"), shareText(null), valueText(0, "percent"), valueText("2026-12-01T10:00:00Z", "date")]).toEqual([UNKNOWN, UNKNOWN, UNKNOWN, "0%", "Dec 1, 2026"]);
  });
  it("says what an album's plays can't tell", () => {
    expect(heardText({ tracks: 12, tracks_heard: 8, tracks_not_known: 0 })).toBe("8 of 12 tracks heard to the end");
    expect(heardText({ tracks: 12, tracks_heard: 8, tracks_not_known: 2 })).toContain("of 2 more it isn’t known");
    expect(coverageText({ known: 812, total: 1204, of: "plays", since: "2026-12-18" })).toBe("Known for 812 of 1,204 plays, recorded since Dec 18, 2026");
  });
});

describe("addresses", () => {
  it("keep the period and the comparison", () => {
    expect(search({ preset: "last_30" }, "previous")).toBe("?period=last_30&compare=previous");
    expect(search(null)).toBe("");
    expect(oneHref("artist", "a1", { spec: "year:2015" })).toBe("/insights/artists/a1?period=year%3A2015");
    expect(comparedHref(["a1", "a2"], { from: "2026-01-01", to: "2026-01-31" })).toBe("/insights/artists/compare?from=2026-01-01&to=2026-01-31&ids=a1&ids=a2");
    expect(comparedHref([])).toBe("/insights/artists/compare");
  });
  it("write a track's key whole", () => {
    expect(oneHref("track", "x:a/b c")).toBe("/insights/tracks/x%3Aa%2Fb%20c");
  });
  it("lead into the library only to what is there", () => {
    const id = "01a28bbf-cd68-73a9-a7f8-c0d1c3a0928c";
    expect([inLibrary(`t:${id}`), inLibrary(id), inLibrary("x:1"), inLibrary("s:1")]).toEqual([id, id, null, null]);
    expect(libraryHref("track", `t:${id}`)).toBe(`/tracks/${id}`);
    expect(libraryHref("track", `x:${id}`)).toBeNull();
    expect(libraryHref("featured_artist", id)).toBe(`/artists/${id}`);
    expect(libraryHref("decade", "1980")).toBeNull();
    expect(libraryHref("genre", "not-an-id")).toBeNull();
    expect(libraryHref("language", "de")).toBe("/languages/de");
    expect(libraryHref("version_type", "none")).toBeNull();
    expect(libraryHref("artist", null)).toBeNull();
  });
  it("ask for what the page shows", () => {
    expect(askQuery({ period: { preset: "last_30" }, compare: "previous", filter: { field: "artist", op: "eq", value: "a1" } })).toMatchObject({ period: "last_30", compare: "previous", filter: expect.stringContaining("artist") });
    expect(askQuery({ period: null })).toEqual({ compare: undefined, filter: undefined });
  });
});

function ranking(rows: [string, number, number?][], over: { total?: number; previous?: number | null; order?: string; warnings?: string[] } = {}): Ranking {
  const { total = 100, previous = null, order = "plays", warnings = [] } = over;
  const value = (v: number, p?: number) => ({ value: v, previous: p ?? null, change: null, percent: null, new: false });
  return {
    key: "artists",
    label: "Artists",
    order,
    orders: [],
    request: { dataset: "listening", period: { preset: "last_30" } },
    answer: insightsResult({
      columns: [dimensionColumn("artist", "Artist"), metricColumn("plays", "Plays"), metricColumn("listened_ms", "Listening time", { unit: "ms" }), metricColumn("completion_rate", "Completion rate", { unit: "percent" }), metricColumn("rating", "Your rating", { unit: "rating" })],
      comparison: previous === null ? null : { period: span({ label: "before" }), enough_data: true, same_part: false },
      rows: rows.map(([name, plays, before], i) => row({ artist: [name, name] }, { plays: value(plays, before), listened_ms: value(plays * 60_000), completion_rate: value(50), rating: value(4.5) }, { rank: i + 1, rank_change: i === 0 ? 2 : null })),
      totals: { plays: value(total, previous ?? undefined), listened_ms: value(total * 60_000) },
      warnings: warnings.map((code) => ({ code, message: code })),
    }),
  } as unknown as Ranking;
}
const lead = (r: Ranking, first = true) => leadText(r, rankedRows(r), first);

describe("rankings", () => {
  it("answer in one sentence", () => {
    expect(lead(ranking([["Nena", 40], ["Falco", 20]]))).toBe("You played Nena most: 40 plays, 40% of all you played. Falco follows with 20 plays.");
    expect(lead(ranking([["Nena", 1]], { total: 1 }))).toBe("You played Nena most: 1 play, 100% of all you played.");
    expect(lead(ranking([["Nena", 40], ["Falco", 20]], { order: "rating" }))).toMatch(/^You rated Nena highest: .*on average\.$/);
    expect(lead(ranking([["Nena", 40], ["Falco", 20]], { order: "listened_ms" }))).toBe("You listened to Nena longest: 40 min, 40% of all you played. Falco follows with 20 min.");
  });
  it("name everybody who shares the first place, and nobody when there are many", () => {
    expect(lead(ranking([["Nena", 12], ["Falco", 12], ["Ideal", 3]]))).toBe("You played Nena and Falco most: 12 plays each.");
    expect(lead(ranking([["A", 1], ["B", 1], ["C", 1], ["D", 1]]))).toBeNull();
  });
  it("say it only above the first page", () => {
    expect(lead(ranking([["Nena", 40]]), false)).toBeNull();
    expect(lead(ranking([]))).toBeNull();
  });
  it("give no percentages when too little was played", () => {
    const few = ranking([["Nena", 3], ["Falco", 1]], { total: 4, warnings: ["too_little_data"] });
    expect(rankedRows(few).map((r) => r.share)).toEqual([null, null]);
    expect(lead(few)).toBe("You played Nena most: 3 plays. Falco follows with 1 play.");
  });
  it("compare only when something was played before", () => {
    const before = rankedRows(ranking([["Nena", 40, 30], ["Falco", 20, 0]], { previous: 90 }));
    expect(before.map((r) => r.moved)).toEqual([2, null]);
    expect(before.map((r) => r.before)).toEqual(["30 before", null]);
    expect(rankedRows(ranking([["Nena", 40, 0]], { previous: 0 }))[0]).toMatchObject({ moved: undefined, before: null });
    expect(rankedRows(ranking([["Nena", 40]]))[0].moved).toBeUndefined();
  });
  it("write values under a name so that they need no heading", () => {
    const { answer: a } = ranking([["Nena", 12]]);
    const values = a.rows[0].values;
    expect([underText(a, "plays", values.plays), underText(a, "listened_ms", values.listened_ms), underText(a, "completion_rate", values.completion_rate)]).toEqual(["12 plays", "12 min", "50% to the end"]);
    expect(underText(a, "rating", values.rating)).toMatch(/^Your rating: /);
    expect([underText(a, "listened_ms", { value: null }), underText(a, "completion_rate", undefined), cellText(a, "plays", { value: null })]).toEqual(["Time not known", "Not known how often to the end", UNKNOWN]);
  });
  it("say where in the list one is", () => {
    expect([placeText(0, 50, 212), placeText(50, 50, 5000), placeText(0, 8, 8), placeText(0, 1, 1), placeText(100, 0, 100), placeText(0, 50, null)]).toEqual(["1 to 50 of 212", "51 to 100 of 5,000", "All 8", "", "Nothing more.", "1 to 50"]);
  });
  it("put the order's own measure first", () => {
    expect(columnsFor("rating")).toEqual(["rating", "plays", "listened_ms", "completion_rate"]);
    expect(columnsFor("plays")).toEqual(["plays", "listened_ms", "completion_rate"]);
    expect([shareMetric("listened_ms"), shareMetric("rating")]).toEqual(["listened_ms", "plays"]);
  });
  it("read what the server answers", () => {
    const rows = rankedRows(answer<Ranking>("tracks"));
    expect(rows.length).toBe(4);
    for (const r of rows) expect(r).toMatchObject({ id: expect.any(String), label: expect.any(String), rank: expect.any(Number), share: expect.any(Number) });
  });
});

describe("charts", () => {
  const steps = [{ id: "2026-01", label: "January 2026", from: "2026-01-01", to: "2026-01-31", plays: 30, enough_data: true }, { id: "2026-02", label: "February 2026", from: "2026-02-01", to: "2026-02-28", plays: 3, enough_data: false }] as never;
  it("leave a gap that says why where too little was played", () => {
    const data = linesData({ grain: "month", steps, lines: [{ id: "rock", name: "Rock", values: [40, null] }] as never, unit: "percent", valueLabel: "Share", drill: (l, s) => `${l.id}/${s.id}` });
    expect(data.series[0].points).toEqual([
      { key: "2026-01", label: "", value: 40, missing: undefined, drill: "rock/2026-01" },
      { key: "2026-02", label: "", value: null, missing: TOO_FEW, drill: null },
    ]);
  });
  it("need two points to say how something went", () => {
    expect(drawable([{ values: [1, null] }])).toBe(false);
    expect(drawable([{ values: [1, null] }, { values: [null, 2, 0] }])).toBe(true);
  });
  it("name what is gone from the library", () => {
    expect(barsData([{ id: "a", name: null, value: 3 }], { unit: "percent", valueLabel: "Share", pointLabel: "Artist" }).series[0].points[0]).toMatchObject({ label: "No longer in the library", value: 3 });
  });
});

describe("taste", () => {
  it("says a reason once for everything it's true of", () => {
    const unknown = unknownTraits(answer<TasteProfile>("tasteFew").traits);
    expect(unknown.length).toBeLessThan(4);
    expect(unknown[0].labels).toMatch(/^Variety of genres, variety of artists, .* and versions of songs$/);
    expect(unknown[0].reason).not.toMatch(/Not enough data/);
    expect(unknownTraits(answer<TasteProfile>("taste").traits)).toEqual([]);
  });
  it("puts the largest change first, with what it's about", () => {
    const shifts = musicShifts(answer<TasteEvolution>("evolution"));
    expect(shifts.length).toBeGreaterThan(1);
    expect(shifts.map((s) => Math.abs(s.change))).toEqual(shifts.map((s) => Math.abs(s.change)).sort((a, b) => b - a));
    expect(shifts[0].kind).toMatch(/^(Genre|Style|Decade|Language|Kind of recording)$/);
    const { lasting, recent } = shiftCounts(answer<TasteEvolution>("evolution"));
    expect(lasting + recent).toBeGreaterThan(0);
  });
  it("writes the months a change is judged by", () => {
    expect(monthsText([{ label: "January 2026", value: 0 }, { label: "February 2026", value: null }] as never, "percent")).toBe("January 2026: 0%, February 2026: too few plays");
  });
  it("names only coverage it has a word for, and none of which nothing is known", () => {
    const of = "plays";
    expect(namedCoverage([{ key: "genres", known: 3, total: 9, of, since: null }, { key: "subgenres", known: 0, total: 9, of, since: null }, { key: "else", known: 1, total: 9, of, since: null }]).map((c) => c.label)).toEqual(["Genres"]);
  });
  it("takes the search for a sound from the address, and leaves out what makes no sense", () => {
    const ask = (text: string) => soundAsk((name) => new URLSearchParams(text).get(name));
    expect(ask("bpm_min=140&bpm_max=180&energy_level=high&key=8A")).toEqual({ bpm_min: 140, bpm_max: 180, energy_level: "high", key: "8A" });
    expect(ask("bpm_min=180&bpm_max=140")).toEqual({ bpm_min: 180 });
    expect(ask("bpm_min=fast&energy_level=wild&key=H&mood=x&danceability_min=7")).toEqual({});
  });
  it("says what was searched for", () => {
    expect(soundText({ bpm_min: 140, bpm_max: 180, energy_level: "high", key: "8A" })).toBe("Between 140 and 180 BPM, high energy, in A minor · 8A");
    expect(soundText({ bpm_max: 90, mood: "m" }, "Calm")).toBe("90 BPM or slower, mood: Calm");
    expect(soundText({})).toBe("");
    expect(keyName("99Z")).toBe("99Z");
  });
});
