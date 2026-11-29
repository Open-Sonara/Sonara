import { describe, expect, it } from "vitest";
import { displayTimes, spanEnded, spanOf, toSourceTime, toSpanTime } from "@/lib/player/segment";
import {
  addMarkerAt,
  chapterFieldErrors,
  chapterProblems,
  bareLengths,
  fixChoices,
  formatTime,
  initialMode,
  originalOutcome,
  markerBounds,
  markersOf,
  mergeWithNext,
  moveMarker,
  nudgeFor,
  parseTime,
  processRules,
  setTime,
  snap,
  splitAt,
  type DraftChapter,
} from "./compilations";

const ch = (start: number, end: number, title = ""): DraftChapter => ({ key: `${start}`, start_ms: start, end_ms: end, title, artist: null, album: null, excluded: false, uncertain: false });

describe("time inputs", () => {
  it("reads m:ss, h:mm:ss, fractions and plain seconds", () => {
    expect(parseTime("3:42")).toBe(222_000);
    expect(parseTime("03:42")).toBe(222_000);
    expect(parseTime("1:02:35")).toBe(3_755_000);
    expect(parseTime("1:02.5")).toBe(62_500);
    expect(parseTime("0:01:02.250")).toBe(62_250);
    expect(parseTime("75")).toBe(75_000);
    expect(parseTime(" 75.5 ")).toBe(75_500);
    expect(parseTime("1:75")).toBeNull();
    expect(parseTime("1:60:00")).toBeNull();
    expect(parseTime("abc")).toBeNull();
    expect(parseTime("")).toBeNull();
  });

  it("writes times back the same way", () => {
    expect(formatTime(222_000)).toBe("3:42");
    expect(formatTime(3_755_000)).toBe("1:02:35");
    expect(formatTime(62_500)).toBe("1:02.5");
    expect(formatTime(62_250)).toBe("1:02.25");
    expect(formatTime(0)).toBe("0:00");
    for (const ms of [0, 5_100, 62_500, 3_755_000, 7_200_999]) expect(parseTime(formatTime(ms))).toBe(ms);
  });
});

describe("the timeline", () => {
  const touching = [ch(0, 60_000, "A"), ch(60_000, 120_000, "B"), ch(120_000, 200_000, "C")];

  it("shares a marker where chapters touch", () => {
    const markers = markersOf(touching);
    expect(markers.map((m) => m.ms)).toEqual([0, 60_000, 120_000, 200_000]);
    expect(markers[1].refs).toEqual([
      { index: 0, edge: "end" },
      { index: 1, edge: "start" },
    ]);
  });

  it("drags and nudges a shared marker within its neighbours, never overlapping", () => {
    const marker = markersOf(touching)[1];
    expect(markerBounds(touching, marker, 200_000)).toEqual({ min: 1_000, max: 119_000 });
    const moved = moveMarker(touching, marker, snap(75_400, false), 200_000);
    expect(moved[0].end_ms).toBe(75_000);
    expect(moved[1].start_ms).toBe(75_000);
    expect(moveMarker(touching, marker, 500_000, 200_000)[1].start_ms).toBe(119_000);
    expect(snap(75_430, true)).toBe(75_400);
    expect(nudgeFor("ArrowRight", false)).toBe(1_000);
    expect(nudgeFor("ArrowLeft", true)).toBe(-100);
    expect(nudgeFor("PageUp", false)).toBe(10_000);
    expect(nudgeFor("PageDown", false)).toBe(-10_000);
    expect(nudgeFor("Enter", false)).toBeNull();
  });

  it("keeps a lone start between the previous end and its own end, and the last end within the recording", () => {
    const gap = [ch(0, 50_000), ch(60_000, 100_000)];
    const start = markersOf(gap)[2];
    expect(markerBounds(gap, start, 120_000)).toEqual({ min: 50_000, max: 99_000 });
    const end = markersOf(gap)[3];
    expect(moveMarker(gap, end, 999_000, 120_000)[1].end_ms).toBe(120_000);
  });

  it("splits at the playhead, merges with the next, and adds a chapter in a gap", () => {
    const split = splitAt(touching, 1, 90_000);
    expect(split.map((c) => [c.start_ms, c.end_ms])).toEqual([
      [0, 60_000],
      [60_000, 90_000],
      [90_000, 120_000],
      [120_000, 200_000],
    ]);
    expect(splitAt(touching, 1, 60_500)).toBe(touching);
    const merged = mergeWithNext(split, 1);
    expect(merged.map((c) => [c.start_ms, c.end_ms, c.title])).toEqual([
      [0, 60_000, "A"],
      [60_000, 120_000, "B"],
      [120_000, 200_000, "C"],
    ]);
    const added = addMarkerAt([ch(0, 50_000)], 70_000, 120_000);
    expect(added.map((c) => [c.start_ms, c.end_ms])).toEqual([
      [0, 50_000],
      [70_000, 120_000],
    ]);
  });

  it("clamps typed times to the recording, keeps rows in order, and reports overlaps", () => {
    const typed = setTime(touching, 2, "start", 30_000, 200_000);
    expect(typed.map((c) => c.title)).toEqual(["A", "C", "B"]);
    expect(chapterProblems(typed, 200_000)).toEqual({ 1: "Overlaps the chapter before.", 2: "Overlaps the chapter before." });
    expect(setTime(touching, 2, "end", 999_000, 200_000)[2].end_ms).toBe(200_000);
    expect(chapterProblems([ch(10_000, 5_000)], 60_000)).toEqual({ 0: "Ends before it starts." });
    expect(chapterFieldErrors({ "chapters.2.start_ms": ["overlaps"], chapters: ["x"] })).toEqual({ 2: { start_ms: "overlaps" } });
  });
});

describe("playing a part of a compilation", () => {
  const span = spanOf({ source_track_id: "s", start_ms: 60_000, end_ms: 90_000, source_stream_url: "/x" })!;
  it("maps source time to part time and back", () => {
    expect(toSpanTime(75, span)).toBe(15);
    expect(toSpanTime(10, span)).toBe(0);
    expect(toSpanTime(200, span)).toBe(30);
    expect(toSourceTime(15, span)).toBe(75);
    expect(toSourceTime(-5, span)).toBe(60);
    expect(toSourceTime(99, span)).toBe(90);
    expect(displayTimes(75, 300, span)).toEqual({ position: 15, duration: 30 });
    expect(displayTimes(75, 300, null)).toEqual({ position: 75, duration: 300 });
  });

  it("knows when the part is over", () => {
    expect(spanEnded(89.9, span)).toBe(false);
    expect(spanEnded(89.96, span)).toBe(true);
    expect(spanEnded(95, span)).toBe(true);
    expect(spanEnded(95, null)).toBe(false);
    expect(spanOf({ source_track_id: "s", start_ms: 5, end_ms: 5, source_stream_url: "/x" })).toBeNull();
  });
});

describe("the process dialog", () => {
  it("needs permission to split, keeps the original for virtual tracks, and only removes the import's own download", () => {
    const user = { canManageLibrary: false, removable: false };
    expect(processRules("virtual", user).split.allowed).toBe(false);
    expect(processRules("virtual", { ...user, canManageLibrary: true }).original.archive.allowed).toBe(false);
    // A track source, or a link whose audio the library already had, is never removed.
    expect(processRules("split", { canManageLibrary: true, removable: false }).original.remove.allowed).toBe(false);
    expect(processRules("split", { canManageLibrary: true, removable: false }).original.remove.reason).toMatch(/already in your library/);
    expect(processRules("split", { canManageLibrary: true, removable: true }).original.remove.allowed).toBe(true);
    expect(processRules("split", { canManageLibrary: true, removable: true }).original.archive.allowed).toBe(true);
    expect(fixChoices("split", "remove", user)).toEqual({ mode: "virtual", original: "keep" });
    expect(fixChoices("virtual", "archive", { canManageLibrary: true, removable: true })).toEqual({ mode: "virtual", original: "keep" });
    expect(fixChoices("split", "remove", { canManageLibrary: true, removable: true })).toEqual({ mode: "split", original: "remove" });
    expect(fixChoices("split", "remove", { canManageLibrary: true, removable: false })).toEqual({ mode: "split", original: "keep" });
  });

  it("starts on the server's default way to make tracks when it can be used", () => {
    expect(initialMode("split", { canManageLibrary: true, removable: false })).toBe("split");
    expect(initialMode("split", { canManageLibrary: false, removable: false })).toBe("virtual");
    expect(initialMode("split", { canManageLibrary: true, removable: false, ffmpeg: false })).toBe("virtual");
    expect(processRules("split", { canManageLibrary: true, removable: false, ffmpeg: false }).split.reason).toMatch(/FFmpeg/);
    expect(initialMode("virtual", { canManageLibrary: true, removable: false })).toBe("virtual");
    expect(initialMode(undefined, { canManageLibrary: true, removable: false })).toBe("virtual");
  });

  it("says when the original was kept although something else was asked", () => {
    expect(originalOutcome({ original: "kept, because 1 of 3 chapters weren’t made", original_requested: "archive", verified: false })).toEqual({ text: "kept, because 1 of 3 chapters weren’t made", kept: true });
    expect(originalOutcome({ original: "removed", original_requested: "remove", verified: true }).kept).toBe(false);
    expect(originalOutcome({ original: "kept", original_requested: "keep" }).kept).toBe(false);
    expect(originalOutcome({}).text).toBeNull();
  });
});

describe("pasted lengths", () => {
  it("sends bare lengths as durations and anything else as a tracklist", () => {
    expect(bareLengths("3:42\n4:05, 2:58")).toEqual([222_000, 245_000, 178_000]);
    expect(bareLengths("1. Intro 3:42\n2. Song 4:05")).toBeNull();
    expect(bareLengths("0:00")).toBeNull();
    expect(bareLengths("  ")).toBeNull();
  });
});
