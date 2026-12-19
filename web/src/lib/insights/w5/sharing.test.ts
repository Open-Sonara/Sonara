import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readConfig, readAsk, readPeriod, cardsApi } from "./api";
import { askAgain, askFor, askFromAddress, backgroundCss, FIRST_CARD, readColor, sameDesign } from "./cards";
import { chartFrom, kitUnit } from "./chart";
import { cardOptions, chartOut, INK, insightsProfile, keptCard, KINDS, link } from "./fixtures";
import { draftOf, isOn, sameProfile, statisticText, withStatistic } from "./profile";
import type { CardAsk, ProfileConfig } from "./types";
import { delayOptions, delayText, endText, fileName, isOver, linkName, linkNature, usedText, withOrigin, withWhom, yearOf } from "./words";

const day = (iso: string) => iso;

describe("periods as the server writes them", () => {
  it("are sent back without the forms that aren't meant", () => {
    const written = (p: object) => p as Parameters<typeof readPeriod>[0];
    expect(readPeriod(written({ preset: "last_year", from: null, to: null, spec: null }))).toEqual({ preset: "last_year" });
    expect(readPeriod(written({ preset: null, from: "2026-01-01", to: "2026-03-31" }))).toEqual({ from: "2026-01-01", to: "2026-03-31" });
    expect(readPeriod(null)).toEqual({ preset: "last_month" });
    expect(readPeriod(written({ preset: "from_a_later_version" }))).toEqual({ preset: "last_month" });
  });

  it("leave a card without what isn't set in it", () => {
    const ask = { kind: "genres", period: { preset: "last_7", from: null, to: null }, include_imported: null, subject_id: null } as unknown as CardAsk;
    expect(readAsk(ask)).toEqual({ kind: "genres", period: { preset: "last_7" } });
    expect(readAsk({ kind: "blend", subject_id: "b", include_imported: false })).toMatchObject({ subject_id: "b", include_imported: false });
  });

  it("leave a statistic as the page when it has no time of its own", () => {
    const config = { period: { preset: "year", from: null }, delay_days: 1, include_imported: false, show_name: true, statistics: { genres: { on: true, limit: 5, period: null, delay_days: null }, top_artists: { on: true, limit: 10, period: { preset: "last_7", to: null }, delay_days: 0 } } } as unknown as ProfileConfig;
    expect(readConfig(config)).toEqual({ period: { preset: "year" }, delay_days: 1, include_imported: false, show_name: true, statistics: { genres: { on: true, limit: 5 }, top_artists: { on: true, limit: 10, period: { preset: "last_7" }, delay_days: 0 } } });
  });
});

describe("a picture of a card", () => {
  const fetched = vi.fn<typeof fetch>();
  beforeEach(() => void vi.stubGlobal("fetch", fetched));
  afterEach(() => {
    vi.unstubAllGlobals();
    document.cookie = "sonara_csrf=; max-age=0";
  });

  it("comes with what couldn't be drawn", async () => {
    const notes = ["Some letters of “ꦱꦺꦴꦤꦫ” can't be drawn."];
    fetched.mockResolvedValue(new Response("png", { headers: { "X-Insights-Notes": encodeURIComponent(JSON.stringify(notes)) } }));
    const { blob, notes: said } = await cardsApi.picture(FIRST_CARD, null, "png");
    expect(said).toEqual(notes);
    expect(await blob.text()).toBe("png");
    expect(fetched.mock.calls[0][0]).toBe("/api/v1/insights/cards/picture?image=png");
  });

  it("comes without notes when they can't be read", async () => {
    fetched.mockResolvedValue(new Response("png", { headers: { "X-Insights-Notes": "%E0%A4%A" } }));
    expect((await cardsApi.picture(FIRST_CARD, null, "png")).notes).toEqual([]);
  });

  it("says why there is none", async () => {
    fetched.mockResolvedValue(new Response(JSON.stringify({ error: { code: "rate_limited", message: "Too many", details: null } }), { status: 429, headers: { "Retry-After": "12" } }));
    await expect(cardsApi.picture(FIRST_CARD, null, "svg")).rejects.toMatchObject({ status: 429, retryAfterSeconds: 12 });
    fetched.mockRejectedValue(new TypeError("offline"));
    await expect(cardsApi.picture(FIRST_CARD, null, "svg")).rejects.toMatchObject({ status: 0 });
  });
});

describe("a card", () => {
  it("starts with what an address asks for", () => {
    const from = (query: string) => askFromAddress(new URLSearchParams(query));
    expect(from("make=achievement&subject=a1")).toMatchObject({ kind: "achievement", subject_id: "a1" });
    expect(from("make=top_tracks&period=last_year")).toMatchObject({ kind: "top_tracks", period: { preset: "last_year" } });
    expect(from("")).toBeNull();
    expect(from("make=constructor")).toBeNull();
  });

  it("asks only what its kind uses, and a kept one for its own days", () => {
    expect(askFor({ ...FIRST_CARD, subject_id: "x" }, KINDS[0])).not.toHaveProperty("subject_id");
    expect(askFor({ kind: "blend", subject_id: "x" }, KINDS[3])).toHaveProperty("subject_id", "x");
    expect(askAgain(keptCard()).period).toEqual({ from: "2026-11-01", to: "2026-11-30" });
    expect(askAgain(keptCard({ first_day: null, last_day: null })).period).toEqual({ preset: "last_month" });
  });

  it("has colors somebody can type in several ways", () => {
    expect([readColor("#ABC"), readColor("abcdef"), readColor(" #123456 "), readColor("red"), readColor("#12")]).toEqual(["#aabbcc", "#abcdef", "#123456", null, null]);
    expect(backgroundCss(INK)).toBe("linear-gradient(160deg, #101318, #231815)");
    expect(backgroundCss({ colors: { ...INK.colors, background: ["#ffffff"] } })).toBe("#ffffff");
    expect(sameDesign(INK, { ...cardOptions().designs[0].design })).toBe(true);
    expect(sameDesign(INK, { ...INK, align: "center" })).toBe(false);
  });
});

describe("a chart others get", () => {
  it("keeps what isn't known apart from 0, with the server's words", () => {
    const { type, data, weekStarts } = chartFrom(chartOut({ unknown: "not recorded then", previous: [2, null], compared: "October 2026", moves: [1, "new"], week_start: 6 }));
    expect(type).toBe("bar");
    expect(weekStarts).toBe("sunday");
    expect(data.series[0].points).toEqual([
      { key: "0", label: "Mon", value: 3, previous: 2, rankChange: 1 },
      { key: "1", label: "Tue", value: null, missing: "Not recorded then", previous: null, rankChange: null },
    ]);
    expect(data.previousLabel).toBe("October 2026");
    expect(data.axis).toBe("ordinal");
  });

  it("draws a goal, a calendar and one number as the kit does", () => {
    const goal = chartFrom(chartOut({ kind: "progress", labels: ["A", "B"], series: [{ label: "Now", values: [1, 2], unit: null, unknown: null }, { label: "Goal", values: [5, null], unit: null, unknown: null }] }));
    expect(goal.data.series).toHaveLength(1);
    expect(goal.data.series[0].points.map((p) => p.max)).toEqual([5, null]);
    const days = chartFrom(chartOut({ kind: "calendar", labels: ["2026-12-01", "2026-12-02"], header: "" }));
    expect(days.data).toMatchObject({ axis: "time", bucket: "day", pointLabel: "Day" });
    expect(days.data.series[0].points[0]).toMatchObject({ key: "2026-12-01", label: "" });
    const stat = chartFrom(chartOut({ kind: "stat", title: "Plays", labels: [], series: [{ label: "", values: [12], unit: null, unknown: null }], estimated: [0] }));
    expect(stat.data.series[0].points).toEqual([{ key: "0", label: "Plays", value: 12, estimated: true }]);
    expect([kitUnit(""), kitUnit(null), kitUnit("EUR"), kitUnit("ms")]).toEqual(["count", "count", "money:EUR", "ms"]);
  });
});

describe("the public profile", () => {
  it("is off until something is turned on, and a statistic is as the page until it has its own", () => {
    const { config } = insightsProfile();
    expect(isOn(config)).toBe(false);
    const on = withStatistic(config, "top_artists", { on: true });
    expect(isOn(on)).toBe(true);
    expect(statisticText(on, "top_artists")).toBe("Last 365 days, top 5, without the last day");
    const own = withStatistic(on, "top_artists", { period: { preset: "last_7" }, delay_days: 0, limit: 10 });
    expect(statisticText(own, "top_artists")).toBe("Last 7 days, top 10, with today");
    expect(withStatistic(own, "top_artists", { period: undefined, delay_days: undefined, limit: 5 }).statistics.top_artists).toEqual({ on: true, limit: 5 });
    expect(statisticText(withStatistic(config, "achievements", { on: true }), "achievements")).toBe("without the last day");
  });

  it("is the same in whatever order it was written, and with what is off left out", () => {
    const saved = draftOf(insightsProfile());
    const same = { ...saved, config: { ...saved.config, statistics: { genres: { on: false, limit: 5 } } } };
    expect(sameProfile(saved, same)).toBe(true);
    expect(sameProfile(saved, { ...saved, visibility: "public" })).toBe(false);
    expect(sameProfile(saved, { ...saved, config: withStatistic(saved.config, "genres", { on: true }) })).toBe(false);
  });
});

describe("words about what is shared", () => {
  it("say who has it, how often it was opened and until when", () => {
    const person = (name: string) => ({ id: name, username: name.toLowerCase(), display_name: name });
    const role = (code: string) => `“${code}”`;
    expect(withWhom([person("Ana")], null, role)).toBe("Ana");
    expect(withWhom(["Ana", "Ben", "Cem"].map(person), null, role)).toBe("Ana, Ben and Cem");
    expect(withWhom(["Ana", "Ben", "Cem", "Dua"].map(person), null, role)).toBe("Ana, Ben and 2 more");
    expect(withWhom([], null, role)).toBe("Nobody any more");
    expect(withWhom([], "user", role)).toBe("Everyone with the role “user”");
    expect(usedText({ uses: 0, last_used_on: null }, day)).toBe("not opened yet");
    expect(usedText({ uses: 1, last_used_on: "2026-12-01" }, day)).toBe("opened once, last on 2026-12-01");
    const now = Date.parse("2026-12-18T12:00:00Z");
    expect(endText(null, now)).toBe("until you stop it");
    expect(endText("2027-01-17T12:00:00Z", now)).toBe("ends Jan 17, 2027");
    expect(endText("2026-12-01T12:00:00Z", now)).toBe("ended Dec 1, 2026");
    expect([isOver("expired"), isOver("revoked"), isOver("outdated"), isOver("off")]).toEqual([true, true, false, false]);
  });

  it("name a link by its label, its title or what it shows", () => {
    expect(linkName(link())).toBe("For the forum");
    expect(linkName(link({ label: "", title: "My year" }))).toBe("My year");
    expect(linkName(link({ label: "" }))).toBe("Top artists");
    expect(linkName(link({ label: "", kind: "profile", card: null }))).toBe("Your profile");
    expect(linkNature(link())).toBe("Card, as it was then");
    expect(linkNature(link({ mode: "live", delay_days: 7 }))).toBe("Card, kept up to date, without the last 7 days");
    expect(delayText(0)).toBe("with today");
    expect(delayOptions(5).map((d) => d.value)).toEqual(["0", "1", "2", "5", "7", "14", "30", "90"]);
  });

  it("make file names and lines that work elsewhere", () => {
    expect(fileName("Top tracks, März 2026", "png")).toBe("top-tracks-marz-2026.png");
    expect(fileName("أغانٍ", "svg")).toBe("sonara-card.svg");
    expect(withOrigin('<img src="/api/v1/public/x.png">', "https://music.example")).toBe('<img src="https://music.example/api/v1/public/x.png">');
    expect(withOrigin('<img src="https://other.example/api/v1/public/x.png">', "https://music.example")).toBe('<img src="https://other.example/api/v1/public/x.png">');
    expect([yearOf({ from: "2025-01-01", to: "2025-12-31" }), yearOf({ from: "2025-01-01", to: "2025-12-30" }), yearOf({ preset: "year" })]).toEqual([2025, null, null]);
  });
});
