import { describe, expect, it } from "vitest";
import type { RewindReport } from "@/lib/api/types";
import {
  accuracyText,
  answerSummary,
  artworkSrc,
  challengeLink,
  changeText,
  customKey,
  isoWeek,
  monthKey,
  nextQuestion,
  parsePeriodKey,
  periodTitle,
  quarterKey,
  sharePercent,
  slideTitle,
  storySlides,
  withModuleSlides,
  weekKey,
} from "./rewind";
import { composeShare, shareFileName, shareStrings, SHARE_FORMATS } from "./share-card";

const snap = (title: string) => ({ id: title, title, artists: ["Nova Lines"], album: "Night Signals", album_id: "al", artwork_id: "art-1", year: 2021 });

const report = (over: Partial<RewindReport> = {}): RewindReport => ({
  version: 1,
  kind: "year",
  period: { key: "2026", start: null, end: null, first_day: "2026-01-01", last_day: "2026-11-28", days: 332, tz: "UTC" },
  totals: { listening_ms: 7_440_000, plays: 310, completed: 250, skips: 12, tracks: 80, artists: 25, albums: 30, active_days: 90 },
  available: true,
  cards: [
    { type: "listening_time", minutes: 124, hours: 2.1, previous_minutes: null },
    { type: "top_track", track: snap("Afterglow"), plays: 20, runners_up: [{ track: snap("Opening"), plays: 9 }, { track: null, plays: 3 }] },
    { type: "top_artist", artist: { id: "a1", name: "Nova Lines", artwork_id: null }, plays: 40, runners_up: [] },
    { type: "longest_streak", days: 9, start: "2026-03-01", end: "2026-03-09" },
    { type: "first_track", track: null, played_at: "2026-01-01T10:00:00Z" },
  ],
  personality: { code: "night_owl", name: "The Night Owl", summary: "Late listening.", reasons: ["38% of your plays were at night."], runner_up: null, note: "Just for fun." },
  finalized: true,
  stored: true,
  generated_at: "2026-11-28T10:00:00Z",
  ...over,
});

describe("period keys", () => {
  it("builds and reads every kind", () => {
    expect(quarterKey(2026, 4)).toBe("2026-Q4");
    expect(monthKey(2026, 3)).toBe("2026-03");
    expect(customKey("2026-01-15", "2026-03-31")).toBe("2026-01-15..2026-03-31");
    expect(parsePeriodKey("2026")).toEqual({ kind: "year", year: 2026 });
    expect(parsePeriodKey("2026-Q4")).toEqual({ kind: "quarter", year: 2026, quarter: 4 });
    expect(parsePeriodKey("2026-11")).toEqual({ kind: "month", year: 2026, month: 11 });
    expect(parsePeriodKey("2026-W47")).toEqual({ kind: "week", year: 2026, week: 47 });
    expect(parsePeriodKey("all")).toEqual({ kind: "lifetime" });
    expect(parsePeriodKey("2026-01-15..2026-03-31")).toEqual({ kind: "custom", from: "2026-01-15", to: "2026-03-31" });
  });

  it("rejects what the server would", () => {
    for (const bad of ["2026-13", "2026-Q5", "2026-W54", "2026-02-30..2026-03-01", "2026-03-01..2026-02-01", "wrapped", "", "2026-1"]) expect(parsePeriodKey(bad)).toBeNull();
  });

  it("finds ISO weeks, including across the new year", () => {
    expect(isoWeek(new Date(2026, 10, 28))).toEqual({ year: 2026, week: 48 });
    expect(isoWeek(new Date(2021, 0, 3))).toEqual({ year: 2020, week: 53 });
    expect(isoWeek(new Date(2024, 11, 30))).toEqual({ year: 2025, week: 1 });
    expect(weekKey(new Date(2026, 0, 5))).toBe("2026-W02");
  });

  it("titles periods in plain words", () => {
    expect(periodTitle("2026")).toBe("2026");
    expect(periodTitle("2026-Q4")).toBe("Q4 2026");
    expect(periodTitle("2026-11")).toBe("November 2026");
    expect(periodTitle("2026-W47")).toBe("Week 47, 2026");
    expect(periodTitle("all")).toBe("All time");
    expect(periodTitle("2026-01-15..2026-03-31")).toBe("Jan 15 – Mar 31, 2026");
    expect(periodTitle("2025-12-20..2026-01-05")).toBe("Dec 20, 2025 – Jan 5, 2026");
  });
});

describe("the story", () => {
  it("shows only the cards the report has, skipping empty ones, and the personality last", () => {
    const slides = storySlides(report());
    expect(slides.map((s) => (s.kind === "card" ? s.card.type : s.kind))).toEqual(["listening_time", "top_track", "top_artist", "longest_streak", "personality"]);
  });

  it("puts module cards after Sonara’s own cards and before the personality", () => {
    const extra = [{ kind: "module" as const, moduleId: "m", moduleName: "M", title: "Scanner year", source: "/rewind/year" }];
    const slides = withModuleSlides(storySlides(report()), extra);
    expect(slides.map((s) => (s.kind === "card" ? s.card.type : s.kind))).toEqual(["listening_time", "top_track", "top_artist", "longest_streak", "module", "personality"]);
    expect(slideTitle(slides[4])).toBe("Scanner year");
    expect(withModuleSlides([], extra).map((s) => s.kind)).toEqual(["module"]);
  });

  it("ignores card types it doesn't know yet", () => {
    const r = report({ cards: [{ type: "listening_time", minutes: 5, hours: 0.1, previous_minutes: null }, { type: "future_card" } as never], personality: null });
    expect(storySlides(r)).toHaveLength(1);
  });

  it("has nothing to show when the period isn't available", () => {
    expect(storySlides(report({ available: false }))).toEqual([]);
  });

  it("formats shares and changes", () => {
    expect(sharePercent(0.456)).toBe("46%");
    expect(changeText(120, 100)).toBe("+20% on the period before");
    expect(changeText(80, 100)).toBe("−20% on the period before");
    expect(changeText(100, 100)).toBe("The same as the period before");
    expect(changeText(100, null)).toBeNull();
    expect(changeText(100, 0)).toBeNull();
    expect(artworkSrc("abc", 256)).toBe("/api/v1/artwork/abc?size=256");
    expect(artworkSrc(null)).toBeNull();
  });
});

describe("quizzes", () => {
  it("resumes at the first unanswered question", () => {
    const q = { questions: [{}, {}, {}] as never[], answers: [{ question: 0 }, { question: 2 }] as never[] };
    expect(nextQuestion(q)).toBe(1);
    expect(nextQuestion({ ...q, answers: [{ question: 0 }, { question: 1 }, { question: 2 }] as never[] })).toBeNull();
  });

  it("describes scores", () => {
    expect(accuracyText(0.8)).toBe("80%");
    expect(answerSummary({ correct: true, points: 180, streak: 3 })).toBe("+180 points · streak 3");
    expect(answerSummary({ correct: true, points: 150, streak: 1 })).toBe("+150 points");
    expect(answerSummary({ correct: false, points: 0, streak: 0 })).toMatch(/No points/);
    expect(challengeLink("https://music.example/", "Ab12_x")).toBe("https://music.example/rewind/challenge/Ab12_x");
  });
});

describe("share cards", () => {
  it("draw only the listener's own figures and names, never an address or username", () => {
    const c = composeShare(report(), { periodTitle: "2026", displayName: null });
    const text = shareStrings(c).join(" | ");
    expect(text).toContain("124");
    expect(text).toContain("minutes listened");
    expect(text).toContain("Nova Lines");
    expect(text).toContain("1. Afterglow — Nova Lines");
    expect(text).toContain("My year in music");
    expect(text).toContain("The Night Owl");
    expect(text).not.toContain(window.location.host);
    expect(text).not.toMatch(/https?:\/\/|localhost|\/api\/|e2e-admin|@/);
    expect(c.artworkUrl).toBe("/api/v1/artwork/art-1?size=512");
    expect(c.list).toHaveLength(2);
  });

  it("add the display name only when asked", () => {
    expect(composeShare(report({ kind: "month" }), { periodTitle: "March 2026", displayName: "Zoey" }).owner).toBe("Zoey’s month in music");
    expect(composeShare(report(), { periodTitle: "2026", displayName: "   " }).owner).toBe("My year in music");
    expect(composeShare(report({ kind: "lifetime" }), { periodTitle: "All time" }).owner).toBe("My music, all time");
  });

  it("come in story, square and wide sizes with safe file names", () => {
    expect(SHARE_FORMATS.story).toMatchObject({ width: 1080, height: 1920 });
    expect(SHARE_FORMATS.square).toMatchObject({ width: 1080, height: 1080 });
    expect(SHARE_FORMATS.wide).toMatchObject({ width: 1200, height: 630 });
    expect(shareFileName("2026-Q4", "story")).toBe("sonara-rewind-2026-Q4-story.png");
    expect(shareFileName("2026-01-15..2026-03-31", "wide")).toBe("sonara-rewind-2026-01-15-to-2026-03-31-wide.png");
  });

  it("fall back to the totals when there is no listening-time card", () => {
    const c = composeShare(report({ cards: [] }), { periodTitle: "2026" });
    expect(c.headline.value).toBe("124");
    expect(c.topArtist).toBeNull();
    expect(c.list).toEqual([]);
  });
});
