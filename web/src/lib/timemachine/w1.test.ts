import { afterEach, describe, expect, it } from "vitest";
import { buildMixConfig, countsLine, defaultDraft, draftFromConfig, generatedMixId, isSeed, MAX_SEED, skippedReason } from "./mixes";
import { prefersReducedMotion } from "./motion";
import { dateWords, missingYears, onThisDayEvidence, sameDateIn, yearRunText } from "./on-this-day";
import { approximateText, rangeError, sessionItemNote, sessionTimes } from "./sessions";
import { changedPreferences, exclusionText, isApproxDate, quietAt, validatePreferences } from "./settings";
import {
  calendarGrid,
  cellLabel,
  dayGrid,
  defaultMarkerSources,
  findCell,
  hourGrid,
  markersParam,
  markerText,
  monthGrid,
  moveInGrid,
  onThisDayDate,
  parsePlace,
  placeForSpec,
  placeQuery,
  placeRequest,
  placeTrail,
  stepPlace,
} from "./timeline";
import type { TimeMachinePreferences, TimelineBucket } from "./types";

const params = (q: string) => new URLSearchParams(q);
const bucket = (start: string, plays: number, over: Partial<TimelineBucket> = {}): TimelineBucket => ({
  start,
  end: start,
  label: start,
  plays,
  events: plays,
  listened_ms: plays * 180_000,
  unknown_duration: 0,
  state: plays > 0 ? "activity" : "silent",
  silent_sources: [],
  ...over,
});

describe("timeline places", () => {
  it("reads and writes places from the address, falling back to all years", () => {
    expect(parsePlace(params("view=year&at=2019"))).toEqual({ view: "year", at: "2019", from: null, to: null });
    expect(parsePlace(params("view=month&at=2019-13"))).toEqual({ view: "years", at: null, from: null, to: null });
    expect(parsePlace(params("view=day&at=2019-02-30")).view).toBe("years");
    expect(parsePlace(params("view=range&from=2019-03-01&to=2019-02-01")).view).toBe("years");
    expect(placeQuery({ view: "month", at: "2019-06", from: null, to: null }, "day:2019-06-12")).toBe("?view=month&at=2019-06&period=day%3A2019-06-12");
    expect(placeQuery({ view: "years", at: null, from: null, to: null })).toBe("");
  });

  it("asks for one bounded answer per view", () => {
    const today = "2026-12-13";
    expect(placeRequest({ view: "years", at: null, from: null, to: null }, today, "2019-04-02")).toEqual({ zoom: "year", start: "2019-01-01", end: "2026-12-31" });
    expect(placeRequest({ view: "years", at: null, from: null, to: null }, today, "1950-01-01").start).toBe("1987-01-01"); // 40 years at most
    expect(placeRequest({ view: "year", at: "2019", from: null, to: null }, today, null)).toEqual({ zoom: "month", start: "2019-01-01", end: "2019-12-31" });
    expect(placeRequest({ view: "month", at: "2024-02", from: null, to: null }, today, null)).toEqual({ zoom: "month", start: "2024-02-01", end: "2024-02-29" });
    expect(placeRequest({ view: "day", at: "2024-02-29", from: null, to: null }, today, null)).toEqual({ zoom: "day", start: "2024-02-29", end: "2024-02-29" });
    expect(placeRequest({ view: "range", at: null, from: "2019-03-15", to: "2020-01-10" }, today, null).zoom).toBe("month");
    expect(placeRequest({ view: "range", at: null, from: "2015-03-15", to: "2020-01-10" }, today, null)).toEqual({ zoom: "year", start: "2015-03-01", end: "2020-01-31" });
  });

  it("steps, zooms out and opens periods", () => {
    expect(stepPlace({ view: "month", at: "2019-01", from: null, to: null }, -1)?.at).toBe("2018-12");
    expect(stepPlace({ view: "day", at: "2019-12-31", from: null, to: null }, 1)?.at).toBe("2020-01-01");
    expect(stepPlace({ view: "years", at: null, from: null, to: null }, 1)).toBeNull();
    expect(placeTrail({ view: "day", at: "2019-06-12", from: null, to: null }).map((t) => t.label)).toEqual(["All years", "2019", "June 2019", "12 June 2019"]);
    expect(placeForSpec("month:2019-06")).toEqual({ view: "month", at: "2019-06", from: null, to: null });
    expect(placeForSpec("season:2019-summer")).toBeNull();
    expect(onThisDayDate("2019-12-20", "2026-12-13")).toBe("2025-12-20");
    expect(onThisDayDate("2020-02-29", "2027-03-01")).toBe("2027-02-28");
  });
});

describe("timeline grids", () => {
  it("never says the same for no data and silent", () => {
    const silent = cellLabel("1 June 2019", bucket("2019-06-01", 0, { silent_sources: ["Last.fm"] }), [], []);
    const none = cellLabel("2 June 2019", bucket("2019-06-02", 0, { state: "no_data" }), [], []);
    expect(silent).toBe("1 June 2019: No plays recorded by Last.fm.");
    expect(none).toBe("2 June 2019: No source of your listening history covers this time.");
    expect(cellLabel("3 June 2019", bucket("2019-06-03", 2), [{ kind: "milestone", day: "2019-06-03", end_day: null, label: "100th play", id: "m", count: null }], [])).toBe(
      "3 June 2019: 2 plays, 6 min. 1 marker: 100th play.",
    );
  });

  it("lays out years by month, a year by day and a month as a calendar, never past today", () => {
    const years = monthGrid({ buckets: [bucket("2025-11-01", 5), bucket("2025-12-01", 0, { state: "no_data" }), bucket("2026-01-01", 10)], markers: [] }, "2026-01-15", "All");
    expect(years.rows.map((r) => r.header)).toEqual(["2026", "2025"]);
    expect(years.rows[1].cells[10]?.level).toBe(3);
    expect(years.rows[1].cells[11]?.state).toBe("no_data");
    const days = dayGrid({ buckets: [bucket("2026-01-01", 1), bucket("2026-01-02", 4), bucket("2026-01-20", 9)], markers: [] }, "2026-01-15", "2026");
    expect(days.rows[0].cells.filter(Boolean)).toHaveLength(2);
    const cal = calendarGrid({ buckets: Array.from({ length: 31 }, (_, i) => bucket(`2026-12-${String(i + 1).padStart(2, "0")}`, i)), markers: [] }, "2026-12", "2026-12-13", "monday", "December");
    expect(cal.rows[0].cells[0]).toBeNull(); // 1 December 2026 is a Tuesday
    expect(cal.rows[0].cells[1]?.text).toBe("1");
    expect(cal.rows.flatMap((r) => r.cells).filter(Boolean)).toHaveLength(13);
    const hours = hourGrid({ buckets: [{ ...bucket("2026-12-01", 3), hour: 14 } as TimelineBucket], markers: [] }, "2026-12-01", "Day");
    expect(hours.rows[2].cells[2]?.text).toBe("14:00");
  });

  it("moves through cells with the keyboard, skipping gaps", () => {
    const grid = dayGrid({ buckets: [bucket("2026-01-30", 1), bucket("2026-01-31", 1), bucket("2026-02-01", 1), bucket("2026-02-28", 1)], markers: [] }, "2026-12-31", "2026");
    const start = findCell(grid, "day:2026-01-31")!;
    expect(moveInGrid(grid, start.r, start.c, "ArrowRight")).toEqual({ r: 1, c: 0 }); // wraps to 1 February
    expect(moveInGrid(grid, start.r, start.c, "ArrowDown")).toEqual({ r: 1, c: 27 }); // nearest day in February
    expect(moveInGrid(grid, 1, 0, "End")).toEqual({ r: 1, c: 27 });
    expect(moveInGrid(grid, 1, 27, "Home", true)).toEqual({ r: 0, c: 29 });
    expect(moveInGrid(grid, 0, 29, "a")).toBeNull();
  });

  it("asks for no markers with a name no source has, and offers recovery points only with vault.use", () => {
    expect(markersParam([])).toEqual(["none"]);
    expect(defaultMarkerSources(false)).not.toContain("recovery_points");
    expect(defaultMarkerSources(true)).not.toContain("recovery_points"); // off until turned on
    expect(markerText({ kind: "era", day: "2016-03-01", end_day: "2017-09-30", label: "Synthwave", id: "e", count: null })).toBe("Listening era: Synthwave, 1 March 2016 – 30 September 2017");
  });
});

describe("On This Day", () => {
  it("maps leap days and words dates", () => {
    expect(sameDateIn("2024-02-29", 2023)).toBe("2023-02-28");
    expect(sameDateIn("2024-02-29", 2020)).toBe("2020-02-29");
    expect(dateWords("2026-12-13")).toBe("13 December");
    expect(onThisDayEvidence({ evidence: { plays: 2 } } as never, "nearby")).toBe("Played 2 times in the days around it");
    expect(onThisDayEvidence({ evidence: { plays: 1 } } as never, "day")).toBe("Played once that day");
  });

  it("says why each missing year is missing, never that nothing was played", () => {
    const runs = missingYears(
      { day: "2026-12-13", first_known: "2018-05-01", window: 1, years: [{ year: 2025 } as never] },
      {
        sources: [
          { key: "native", kind: "native", name: "Sonara", included: true, first_day: "2023-01-01", last_day: "2026-12-13" } as never,
          { key: "s", kind: "imported", name: "Last.fm", included: false, first_day: "2018-05-01", last_day: "2020-12-31" } as never,
        ],
        pauses: [{ from: "2024-12-10T00:00:00Z", to: "2024-12-20T00:00:00Z" }],
      },
    );
    expect(runs).toEqual([
      { from: 2024, to: 2024, reason: "paused" },
      { from: 2023, to: 2023, reason: "silent" },
      { from: 2021, to: 2022, reason: "no_data" },
      { from: 2018, to: 2020, reason: "excluded" },
    ]);
    expect(yearRunText(runs[2])).toBe("2021–2022");
  });
});

describe("sessions", () => {
  it("says when times are approximate and spans midnight", () => {
    const s = { day: "2026-12-12", start: "2026-12-12T22:30:00Z", end: "2026-12-13T00:45:00Z", approximate: true, approximate_reasons: ["unknown_durations"] };
    expect(sessionTimes(s, "UTC")).toBe("About 22:30 – 00:45 the next day");
    expect(approximateText(s)).toBe("Approximate start and end: some plays don’t say how long they lasted.");
    expect(sessionItemNote({ evidence: { played_ms: 95_000, skipped: true, file: { note: "Played from another file now" } } } as never)).toBe("Played for 1 min 35 s · Skipped · Played from another file now");
    expect(sessionItemNote({ evidence: {} } as never)).toBe("How long it played isn’t known");
    expect(rangeError("2026-01-01", "2026-05-01")).toBe("Choose at most 92 days.");
    expect(rangeError("2026-02-01", "2026-01-01")).toBe("The last day is before the first.");
    expect(rangeError("2026-01-01", "2026-01-31")).toBeNull();
  });
});

describe("soundtrack generator", () => {
  it("sends only what differs from the defaults", () => {
    const { config, errors } = buildMixConfig({ ...defaultDraft("most_played", ["year:2019"]), max_tracks: 30, genre_diversity: 40, include_recommendations: true, seed: MAX_SEED });
    expect(errors).toEqual({});
    expect(config).toEqual({ strategy: "most_played", periods: ["year:2019"], max_tracks: 30, genre_diversity: 0.4, include_recommendations: true, recommendation_mode: "era_discovery", seed: MAX_SEED });
  });

  it("checks every range and combination the API checks", () => {
    const { errors } = buildMixConfig({
      ...defaultDraft("artist_journey"),
      max_tracks: 0,
      target_minutes: 7000,
      chronological: true,
      shuffle: "shuffle",
      include_forgotten: true,
      forgotten: { min_plays: 0, min_days_since: 10, max_recent_plays: null, recent_days: null, rediscovered_days: null },
      seed: "9223372036854775808",
    });
    expect(Object.keys(errors).sort()).toEqual(["artist_id", "forgotten.min_days_since", "forgotten.min_plays", "max_tracks", "seed", "shuffle", "target_minutes"]);
    expect(buildMixConfig({ ...defaultDraft("on_this_day"), day: "2027-01-01" }, "2026-12-13").errors.day).toBe("Choose a date up to today.");
    expect(isSeed("0")).toBe(true);
    expect(isSeed("-1")).toBe(false);
  });

  it("reads a configuration back into a draft", () => {
    const draft = draftFromConfig({ strategy: "forgotten_favorites", periods: ["decade:2010"], genre_diversity: 0.25, forgotten: { min_plays: 20 }, shuffle: "spread_artists" });
    expect(draft.genre_diversity).toBe(25);
    expect(draft.forgotten.min_plays).toBe(20);
    expect(buildMixConfig(draft).config).toEqual({ strategy: "forgotten_favorites", periods: ["decade:2010"], genre_diversity: 0.25, shuffle: "spread_artists", forgotten: { min_plays: 20 } });
  });

  it("names generations, counts and skipped entries", () => {
    expect(generatedMixId({ job: { params: { mix_id: "m1" }, result: {} } } as never)).toBe("m1");
    expect(generatedMixId({ mix: { id: "m2" }, snapshot: null } as never)).toBe("m2");
    expect(countsLine({ entries: 12, references: 3, recommendations: 1 })).toBe("12 entries · 3 can’t be played now · 1 suggestion");
    expect(skippedReason("not_in_library")).toMatch(/^Not in your library/);
  });
});

describe("settings", () => {
  const prefs: TimeMachinePreferences = {
    enabled: true,
    automated: true,
    notifications: false,
    notify_hour: 9,
    quiet_hours: { enabled: true, start: "22:00", end: "08:00" },
    on_this_day_window: 3,
    session_gap_min: 30,
    hemisphere: "north",
    week_starts: "monday",
    era_window: "quarter",
    substitution: { mode: "equivalent", unavailable: "reference" },
    forgotten: { min_plays: 10, min_days_since: 365, max_recent_plays: 0, recent_days: 180, min_affinity: 0, periods: [] },
  };

  it("validates with the API's ranges and sends changed fields whole", () => {
    expect(validatePreferences(prefs)).toEqual({});
    expect(validatePreferences({ ...prefs, session_gap_min: 4, quiet_hours: { ...prefs.quiet_hours, start: "25:00" }, forgotten: { ...prefs.forgotten, min_affinity: 1.5 } })).toEqual({
      session_gap_min: "Enter a whole number from 5 to 240.",
      "quiet_hours.start": "Enter a time like 22:00.",
      "forgotten.min_affinity": "Enter a number from 0 to 1.",
    });
    expect(changedPreferences(prefs, { ...prefs, quiet_hours: { ...prefs.quiet_hours, end: "07:00" } })).toEqual({ quiet_hours: { enabled: true, start: "22:00", end: "07:00" } });
  });

  it("knows quiet hours past midnight and words exclusions", () => {
    expect(quietAt(23, prefs.quiet_hours)).toBe(true);
    expect(quietAt(9, prefs.quiet_hours)).toBe(false);
    expect(quietAt(23, { enabled: true, start: "08:00", end: "08:00" })).toBe(false);
    expect(isApproxDate("2015-09")).toBe(true);
    expect(isApproxDate("2015-13")).toBe(false);
    expect(exclusionText({ kind: "range", label: null, status: "available", start: "2015", end: "2016" })).toBe("2015 to 2016");
    expect(exclusionText({ kind: "artist", label: "Band", status: "gone", start: null, end: null })).toBe("Band (no longer in your library)");
    expect(exclusionText({ kind: "track", label: null, status: "hidden", start: null, end: null })).toBe("A track your library restrictions hide");
  });
});

describe("reduced motion", () => {
  afterEach(() => {
    delete document.documentElement.dataset.motion;
  });
  it("follows Sonara's theme setting as well as the system's", () => {
    document.documentElement.dataset.motion = "reduced";
    expect(prefersReducedMotion()).toBe(true);
    document.documentElement.dataset.motion = "full";
    expect(prefersReducedMotion()).toBe(Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches));
  });
});
