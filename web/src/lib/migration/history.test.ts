import { describe, expect, it } from "vitest";
import type { StatsCoverage } from "@/lib/api/types";
import { coverageNotes, dedupeSecondsError, importedTitle, readHistoryOptions, writeHistoryOptions } from "./history";

function coverage(over: Partial<StatsCoverage> = {}): StatsCoverage {
  return {
    native_events: 10,
    imported_events: 0,
    excluded_events: 0,
    unknown_duration_events: 0,
    unknown_duration_plays: 0,
    day_precision_events: 0,
    unmatched_events: 0,
    estimated_listening_ms: null,
    imported_aggregates: null,
    history_starts_at: "2020-01-01T00:00:00Z",
    imported_included: true,
    incomplete: false,
    notes: [],
    ...over,
  };
}

describe("history plan options", () => {
  it("reads what the server reads and falls back to its defaults", () => {
    expect(readHistoryOptions(undefined)).toEqual({ ambiguous: "separate", already_contains: [], review_unmatched: false });
    expect(readHistoryOptions({ dedupe_seconds: 120, ambiguous: "review", already_contains: ["a", "a", 3, "b"], review_unmatched: true })).toEqual({
      dedupe_seconds: 120,
      ambiguous: "review",
      already_contains: ["a", "b"],
      review_unmatched: true,
    });
    // out of range, not whole or the wrong type: the server's setting applies
    for (const bad of [-1, 3601, 1.5, "60"]) expect(readHistoryOptions({ dedupe_seconds: bad }).dedupe_seconds).toBeUndefined();
    expect(readHistoryOptions({ ambiguous: "merge" }).ambiguous).toBe("separate");
  });

  it("writes only what was chosen and keeps other keys", () => {
    const written = writeHistoryOptions({ ambiguous: "review", already_contains: ["x"], review_unmatched: false }, { dedupe_seconds: 30, other: 1 });
    expect(written).toEqual({ other: 1, ambiguous: "review", already_contains: ["x"], review_unmatched: false });
    expect(writeHistoryOptions({ dedupe_seconds: 0, ambiguous: "separate", already_contains: [], review_unmatched: true })).toMatchObject({ dedupe_seconds: 0 });
  });

  it("validates the duplicate tolerance as it's typed", () => {
    expect(dedupeSecondsError(null)).toBeNull();
    expect(dedupeSecondsError(Number.NaN)).toBeNull(); // empty: the server's setting
    expect(dedupeSecondsError(0)).toBeNull();
    expect(dedupeSecondsError(3600)).toBeNull();
    expect(dedupeSecondsError(3601)).toMatch(/0 to 3,600/);
    expect(dedupeSecondsError(2.5)).toMatch(/0 to 3,600/);
  });
});

describe("coverage notes", () => {
  it("say nothing when the numbers are native plays only", () => {
    expect(coverageNotes(coverage())).toEqual([]);
    expect(coverageNotes(undefined)).toEqual([]);
  });

  it("explain imported plays, missing durations, day precision, unmatched plays and undated counts", () => {
    const notes = coverageNotes(
      coverage({
        imported_events: 1200,
        unknown_duration_plays: 1,
        unknown_duration_events: 1,
        estimated_listening_ms: 3 * 3_600_000,
        day_precision_events: 2,
        unmatched_events: 5,
        imported_aggregates: { plays: 150, tracks: 1, sources: 1, counted: true },
        incomplete: true,
        notes: ["unknown_durations", "undated_plays", "day_precision", "starts_mid_period"],
      }),
    );
    expect(notes).toEqual([
      "Includes 1,200 imported plays from other services.",
      "1 play imported without a duration counts as a play but adds no listening time. With the tracks’ full lengths it would be about 3 hours.",
      "2 plays are known only to the day, so they’re left out of the hours of the day.",
      "5 imported plays of recordings not in your library count in the totals but not in the top lists.",
      "150 imported play counts without dates aren’t in any period’s numbers; they’re in the tracks’ total play counts.",
      "Your listening history starts partway through this period.",
    ]);
  });

  it("say when imported history is left out", () => {
    expect(coverageNotes(coverage({ excluded_events: 4, notes: ["imported_excluded"] }))).toEqual(["4 imported plays from sources you left out aren’t counted."]);
    expect(coverageNotes(coverage({ imported_included: false, notes: ["imported_excluded"] }))).toEqual([
      "Imported listening history isn’t counted here (your choice in Privacy settings).",
    ]);
  });
});

describe("imported play labels", () => {
  it("name the source and what it couldn't say", () => {
    expect(importedTitle({ imported_from: "Last.fm", time_precision: "second", duration_known: false })).toBe("Imported from Last.fm; how long it played isn’t known");
    expect(importedTitle({ imported_from: null, time_precision: "day", duration_known: true })).toBe("Imported from another service; known only to the day");
    expect(importedTitle({ imported_from: "Spotify", time_precision: "minute" })).toBe("Imported from Spotify; time known to the minute");
  });
});
