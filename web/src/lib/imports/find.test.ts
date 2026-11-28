import { describe, expect, it } from "vitest";
import type { ImportFindProgress } from "@/lib/api/types";
import { VERDICT_LABELS, candidateVerdict, durationComparison, findProgressLabel, findSummary, hasOwnSources, isFindRunning, isOwnSource, ownSourceLabel, youtubeState } from "./find";

const progress = (over: Partial<ImportFindProgress> = {}): ImportFindProgress => ({
  total: 10,
  done: 3,
  found: 2,
  queued: 1,
  not_authorized: 0,
  download: true,
  ...over,
});

describe("find on YouTube", () => {
  it("knows when a run is in progress", () => {
    expect(isFindRunning({ state: "matching", find: progress() })).toBe(true);
    expect(isFindRunning({ state: "ready", find: progress({ finished: true }) })).toBe(false);
    expect(isFindRunning({ state: "matching", find: null })).toBe(false);
  });

  it("words progress and summaries", () => {
    expect(findProgressLabel(progress())).toBe("Searching YouTube… 3 of 10 checked · 2 found · 1 queued for download");
    expect(findProgressLabel(progress({ found: 0, download: false }))).toBe("Searching YouTube… 3 of 10 checked");
    expect(findSummary(progress({ found: 4, queued: 3 }))).toBe("Found likely matches for 4 of 10 tracks. 3 downloads queued.");
    expect(findSummary(progress({ found: 0, queued: 0 }))).toBe("Found likely matches for 0 of 10 tracks. Nothing was confident enough to download automatically.");
    expect(findSummary(progress({ total: 1, found: 1, download: false }))).toBe("Found likely matches for 1 of 1 track.");
  });

  it("grades candidates against the thresholds", () => {
    expect(candidateVerdict(97)).toBe("confident");
    expect(candidateVerdict(85)).toBe("possible");
    expect(candidateVerdict(60)).toBe("none");
    expect(candidateVerdict(null)).toBe("none");
    expect(candidateVerdict(90, { auto: 90, review: 70 })).toBe("confident");
    expect(VERDICT_LABELS.none).toBe("No confident match — review candidates");
  });

  it("compares durations", () => {
    expect(durationComparison(221, 220_000)).toBe("3:41 (imported 3:40)");
    expect(durationComparison(221, null)).toBe("3:41");
    expect(durationComparison(null, 220_000)).toBe("imported 3:40");
    expect(durationComparison(null, null)).toBeNull();
  });

  it("decides what an entry's YouTube section shows", () => {
    const candidate = { url: "u", title: "t", artist: null, channel: null, duration_s: null, score: 60, factors: {} };
    expect(youtubeState({ status: "unmatched", found_candidates: [candidate] }, true)).toBe("results");
    expect(youtubeState({ status: "unmatched", found_candidates: [] }, true)).toBe("none");
    expect(youtubeState({ status: "unmatched", found_candidates: [] }, false)).toBe("hidden");
    expect(youtubeState({ status: "matched", found_candidates: [candidate] }, true)).toBe("hidden");
  });
});

describe("an import's own source (Jamendo, the Internet Archive, feeds)", () => {
  it("recognizes the own-source candidate and says where it's from", () => {
    expect(isOwnSource({ factors: { own_source: true } })).toBe(true);
    expect(isOwnSource({ factors: { title: 1 } })).toBe(false);
    expect(isOwnSource(null)).toBe(false);
    expect(ownSourceLabel({ channel: "Jamendo" })).toBe("From Jamendo");
    expect(ownSourceLabel({ channel: "Internet Archive" })).toBe("From the Internet Archive");
    expect(ownSourceLabel({ channel: "Feeds" })).toBe("From the feed");
    expect(ownSourceLabel({ channel: "RSS and podcast feeds" })).toBe("From the feed");
    expect(ownSourceLabel({ channel: null })).toBe("From its own source");
  });

  it("knows which imports carry their own files", () => {
    expect(hasOwnSources("jamendo")).toBe(true);
    expect(hasOwnSources("internet_archive")).toBe(true);
    expect(hasOwnSources("feed")).toBe(true);
    expect(hasOwnSources("youtube")).toBe(false);
    expect(findProgressLabel(progress(), true)).toMatch(/^Finding sources… 3 of 10 checked/);
    expect(findProgressLabel(progress())).toMatch(/^Searching YouTube…/);
  });
});
