import { describe, expect, it } from "vitest";
import type { RewindReport } from "@/lib/api/types";
import {
  accuracyText,
  answerSummary,
  artworkSrc,
  beforeWords,
  CHALLENGE_DIFFICULTIES,
  challengeLink,
  changeText,
  customKey,
  DIFFICULTIES,
  isoWeek,
  looksLikeTimeZone,
  monthKey,
  nextQuestion,
  parsePeriodKey,
  parseScopeKey,
  periodTitle,
  plural,
  quarterKey,
  quizPeriodOptions,
  reportTitle,
  rewindHref,
  rewindPreferences,
  sharePercent,
  slideTitle,
  storySlides,
  TIME_BONUS_TEXT,
  timeZones,
  withModuleSlides,
  weekKey,
  weekKeyOfDay,
  weekRange,
  weeksByYear,
} from "./rewind";
import { composeShare, shareData, shareFileName, shareStrings, shareSupport, SHARE_FORMATS } from "./share-card";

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

describe("weeks", () => {
  it("finds the ISO week of any day", () => {
    expect(weekKeyOfDay("2026-11-29")).toBe("2026-W48");
    expect(weekKeyOfDay("2025-05-20")).toBe("2025-W21");
    expect(weekKeyOfDay("2024-12-30")).toBe("2025-W01"); // belongs to the next ISO year
    expect(weekKeyOfDay("2021-01-03")).toBe("2020-W53");
    expect(weekKeyOfDay("2026-02-30")).toBeNull();
    expect(weekKeyOfDay("")).toBeNull();
  });

  it("names a week's days", () => {
    expect(weekRange("2025-05-19")).toBe("May 19 – 25");
    expect(weekRange("2025-03-31")).toBe("Mar 31 – Apr 6");
    expect(weekRange("2024-12-30")).toBe("Dec 30 – Jan 5, 2025");
  });

  it("groups weeks with listening by ISO year, newest first", () => {
    const w = (year: number, week: number) => ({ key: `${year}-W${String(week).padStart(2, "0")}`, year, week, first_day: "2025-01-06", plays: 1 });
    expect(weeksByYear([w(2024, 3), w(2025, 2), w(2025, 21)]).map((g) => [g.year, g.weeks.map((x) => x.week)])).toEqual([
      [2025, [21, 2]],
      [2024, [3]],
    ]);
  });

  it("lets a quiz be about any week with listening, not just this one", () => {
    const now = new Date(2026, 10, 29);
    const options = quizPeriodOptions("2025-W10", {
      years: [{ year: 2025, plays: 9, quarters: [{ quarter: 2, plays: 9 }], months: [{ month: 5, plays: 9 }] }],
      weeks: [
        { key: "2025-W21", year: 2025, week: 21, first_day: "2025-05-19", plays: 6 },
        { key: "2025-W10", year: 2025, week: 10, first_day: "2025-03-03", plays: 3 },
      ],
    }, now);
    const values = options.map((o) => o.value);
    expect(values.slice(0, 2)).toEqual(["all", "2026-W48"]);
    expect(values).toEqual(expect.arrayContaining(["2025", "2025-Q2", "2025-05", "2025-W21", "2025-W10"]));
    expect(new Set(values).size).toBe(values.length);
    expect(options.find((o) => o.value === "2025-W21")?.label).toBe("Week 21, 2025 (May 19 – 25)");
    expect(options[1].label).toBe("This week (Week 48, 2026)");
  });
});

describe("Rewinds of one artist or genre (Phase 43)", () => {
  const id = "0192f0c4-1111-7222-8333-444455556666";
  const scope = { kind: "artist" as const, id, name: "Nova Lines", artwork_id: "art-9" };

  it("are named in the address and the title", () => {
    expect(rewindHref("2026")).toBe("/rewind/2026");
    expect(rewindHref("2026", scope)).toBe(`/rewind/2026?about=artist:${id}`);
    expect(parseScopeKey(`artist:${id}`)).toEqual({ kind: "artist", id });
    expect(parseScopeKey(`genre:${id}`)).toEqual({ kind: "genre", id });
    for (const bad of [null, "", "artist", `album:${id}`, "artist:../x", `artist:${id}&x=1`]) expect(parseScopeKey(bad)).toBeNull();
    expect(reportTitle("2026-11", scope)).toBe("Nova Lines, November 2026");
    expect(reportTitle("2026-11", null)).toBe("November 2026");
  });

  it("have their own share card and file name", () => {
    const c = composeShare(report({ scope }), { periodTitle: "2026", displayName: null });
    expect(c.owner).toBe("My year with Nova Lines");
    expect(c.artworkUrl).toBe("/api/v1/artwork/art-9?size=512");
    expect(c.footer).toContain(plural(report().totals.tracks, "track"));
    expect(c.footer).not.toContain("artist");
    expect(composeShare(report({ kind: "lifetime", scope: { ...scope, kind: "genre", name: "Folk" } }), { periodTitle: "All time", displayName: "Zoey" }).owner).toBe("Zoey’s time with Folk");
    expect(shareFileName("2026", "story", "Beyoncé & Jay/Z")).toBe("sonara-rewind-2026-beyonce-jay-z-story.png");
    expect(shareFileName("2026", "story", "日本")).toBe("sonara-rewind-2026-story.png");
  });

  it("say what changes are measured against", () => {
    const running = { compared_with: { first_day: "2025-01-01", last_day: "2025-06-15", same_part: true } };
    expect(changeText(30, 20, beforeWords(running))).toBe("+50% on the same part of the period before");
    expect(changeText(30, 20, beforeWords({ compared_with: null }))).toBe("+50% on the period before");
    expect(changeText(30, 0, beforeWords(running))).toBeNull();
  });
});

describe("time zones and Rewind preferences", () => {
  it("lists the browser's zones with UTC first", () => {
    const zones = timeZones();
    if (zones.length > 0) {
      expect(zones[0]).toBe("UTC");
      expect(zones).toContain("Europe/Berlin");
      expect(zones.filter((z) => z === "UTC")).toHaveLength(1);
    }
  });

  it("accepts zone-shaped names only", () => {
    for (const ok of ["UTC", "Europe/Berlin", "America/Argentina/Buenos_Aires", "Etc/GMT+5"]) expect(looksLikeTimeZone(ok)).toBe(true);
    for (const bad of ["", "Europe/", "/Berlin", "Europe Berlin", "a".repeat(65), "../etc"]) expect(looksLikeTimeZone(bad)).toBe(false);
  });

  it("shows the personality unless it was turned off", () => {
    expect(rewindPreferences(null).showPersonality).toBe(true);
    expect(rewindPreferences({ preferences: {} }).showPersonality).toBe(true);
    expect(rewindPreferences({ preferences: { rewind: { show_personality: true } } }).showPersonality).toBe(true);
    expect(rewindPreferences({ preferences: { rewind: { show_personality: false } } }).showPersonality).toBe(false);
    expect(rewindPreferences({ preferences: { rewind: "nonsense" } }).showPersonality).toBe(true);
  });
});

describe("quizzes", () => {
  it("resumes at the first unanswered question", () => {
    const q = { question_count: 3, answers: [{ question: 0 }, { question: 2 }] as never[] };
    expect(nextQuestion(q)).toBe(1);
    expect(nextQuestion({ ...q, answers: [{ question: 0 }, { question: 1 }, { question: 2 }] as never[] })).toBeNull();
  });

  it("describes difficulties as they behave", () => {
    // Challenges use random library songs: their hints never talk about how often you played something.
    for (const text of Object.values(CHALLENGE_DIFFICULTIES)) expect(text).not.toMatch(/played|your/i);
    expect(CHALLENGE_DIFFICULTIES.easy).toMatch(/Random songs/);
    expect(DIFFICULTIES.find((d) => d.value === "hard")?.description).toMatch(/closer choices/);
    expect(DIFFICULTIES.find((d) => d.value === "expert")?.description).toMatch(/similar artists/);
    expect(TIME_BONUS_TEXT).toMatch(/server/);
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

  it("can go to the system share sheet or the clipboard where the browser supports it", () => {
    const file = new File([new Uint8Array([137, 80, 78, 71])], "sonara-rewind-2026-story.png", { type: "image/png" });
    const share = () => Promise.resolve();
    expect(shareSupport({ navigator: { share, canShare: () => true, clipboard: { write: () => Promise.resolve() } }, ClipboardItem: class {} }, file)).toEqual({ share: true, copy: true });
    expect(shareSupport({ navigator: { share, canShare: () => false } }, file)).toEqual({ share: false, copy: false }); // can't share files
    expect(shareSupport({ navigator: { share } }, file).share).toBe(false); // no canShare: files unsupported
    expect(shareSupport({ navigator: { clipboard: { write: () => Promise.resolve() } } }, file).copy).toBe(false); // no ClipboardItem
    expect(shareSupport({ navigator: { share, canShare: () => { throw new Error("nope"); } } }, file).share).toBe(false);
    expect(shareSupport({}, null)).toEqual({ share: false, copy: false });
  });

  it("share only the image and a title: no link, address, username or path", () => {
    const file = new File([new Uint8Array([1])], "card.png", { type: "image/png" });
    const data = shareData(file, "2026");
    expect(data).toEqual({ files: [file], title: "My Sonara Rewind: 2026" });
    expect("url" in data).toBe(false);
    expect(JSON.stringify({ title: data.title, text: data.text })).not.toMatch(/https?:|localhost|\/api\/|@|e2e-admin/);
  });

  it("fall back to the totals when there is no listening-time card", () => {
    const c = composeShare(report({ cards: [] }), { periodTitle: "2026" });
    expect(c.headline.value).toBe("124");
    expect(c.topArtist).toBeNull();
    expect(c.list).toEqual([]);
  });
});
