import { describe, expect, it } from "vitest";
import type { Lyrics, LyricsCandidate } from "@/lib/api/types";
import {
  candidateLyrics,
  candidateSource,
  clampOffset,
  firstLines,
  formatMs,
  keepNote,
  lengthNote,
  previewOffsetLabel,
  previewShortcut,
  replaceNote,
  tapOffset,
  tapTarget,
} from "./preview";

const candidate: LyricsCandidate = {
  id: "lrclib:11",
  source: "lrclib",
  current: false,
  provider_id: "11",
  title: "Northern Lights",
  artist: "Aurora Band",
  album: "Sky",
  duration_ms: 4000,
  duration_match: true,
  signature: true,
  kind: "synced",
  synced: true,
  word_synced: false,
  instrumental: false,
  lines: [
    { time_ms: 500, text: "Over the ridge", words: [] },
    { time_ms: 2000, text: "The sky turns green", words: [] },
    { time_ms: 4000, text: "", words: [] },
  ],
  plain: "Over the ridge\nThe sky turns green",
  lrc: "[00:00.50]Over the ridge\n[00:02.00]The sky turns green\n[00:04.00]",
  offset_ms: 0,
  locked: false,
};

const stored = (patch: Partial<Lyrics>) => ({ status: "found", source: "lrclib", ...patch }) as Lyrics;
const key = (code: string, mods: Partial<Record<"shiftKey" | "altKey" | "ctrlKey" | "metaKey" | "repeat", boolean>> = {}) => ({
  code,
  shiftKey: false,
  altKey: false,
  ctrlKey: false,
  metaKey: false,
  repeat: false,
  ...mods,
});

describe("the offset", () => {
  it("taps: pressing when a line starts makes the difference the offset", () => {
    expect(tapOffset(2000, 2350)).toBe(350); // the line is sung 0.35 s after its time: show it later
    expect(tapOffset(2000, 1800.4)).toBe(-200);
    expect(tapOffset(0, 90_000)).toBe(60_000); // never past a minute either way
    expect(clampOffset(-75_000)).toBe(-60_000);
  });

  it("reads as words, to the millisecond", () => {
    expect(previewOffsetLabel(0)).toBe("As timed");
    expect(previewOffsetLabel(350)).toBe("Lines 350 ms later");
    expect(previewOffsetLabel(-1200)).toBe("Lines 1.2 s earlier");
    expect(previewOffsetLabel(1205)).toBe("Lines 1.205 s later");
    expect([10, 100, 1000].map(formatMs)).toEqual(["10 ms", "0.1 s", "1 s"]);
  });

  it("taps the next line to come unless one was picked", () => {
    const lines = candidate.lines; // 0.5 s, 2 s, 4 s
    expect(tapTarget(lines, 0, 0, null)).toBe(0);
    expect(tapTarget(lines, 1000, 0, null)).toBe(0); // line 0 showed 0.5 s ago: a tap now still times it
    expect(tapTarget(lines, 2500, 0, null)).toBe(1); // it showed 2 s ago: the next one is timed
    expect(tapTarget(lines, 2500, 600, null)).toBe(0); // shown 0.6 s later, line 0 showed only 1.4 s ago
    expect(tapTarget(lines, 9000, 0, null)).toBe(2); // the last line, past the end
    expect(tapTarget(lines, 2500, 0, 0)).toBe(0);
    expect(tapTarget(lines, 1000, 0, 9)).toBe(2);
    expect(tapTarget([], 1000, 0, null)).toBeNull();
  });

  it("has keys: [ and ] (Shift for 1 s, Alt for 10 ms), T taps, 0 resets", () => {
    expect(previewShortcut(key("BracketLeft"))).toEqual({ type: "nudge", delta: -100 });
    expect(previewShortcut(key("BracketRight", { shiftKey: true }))).toEqual({ type: "nudge", delta: 1000 });
    expect(previewShortcut(key("BracketLeft", { altKey: true }))).toEqual({ type: "nudge", delta: -10 });
    expect(previewShortcut(key("KeyT"))).toEqual({ type: "tap" });
    expect(previewShortcut(key("Digit0"))).toEqual({ type: "reset" });
    expect(previewShortcut(key("KeyT", { repeat: true }))).toBeNull();
    expect(previewShortcut(key("BracketLeft", { ctrlKey: true }))).toBeNull();
    expect(previewShortcut(key("KeyJ"))).toBeNull();
  });
});

describe("candidates", () => {
  it("become lyrics the usual renderers show, with the offset being tried", () => {
    const shown = candidateLyrics(candidate, "t1", 250);
    expect(shown).toMatchObject({ track_id: "t1", status: "found", synced: true, offset_ms: 250, lines: candidate.lines, locked: false });
    expect(candidateLyrics({ ...candidate, synced: false, lines: [], kind: "plain" }, "t1", 250).offset_ms).toBe(0);
    expect(candidateLyrics({ ...candidate, instrumental: true, kind: "instrumental" }, "t1", 0).status).toBe("instrumental");
  });

  it("describe themselves: source, length, first lines", () => {
    expect(candidateSource(candidate)).toBe("LRCLIB");
    expect(candidateSource({ source: "user", current: true })).toBe("In use now · Edited by hand");
    expect(lengthNote(candidate, 4000)).toBe("Matches the song’s length");
    expect(lengthNote({ duration_ms: 12_000, duration_match: false }, 4000)).toBe("8 s longer than the song");
    expect(lengthNote({ duration_ms: 1000, duration_match: false }, 4000)).toBe("3 s shorter than the song");
    expect(lengthNote({ duration_ms: null, duration_match: null }, 4000)).toBeNull();
    expect(firstLines(candidate)).toEqual(["Over the ridge", "The sky turns green"]);
    expect(firstLines({ lines: [], plain: "\nOne\n\nTwo\nThree" }, 2)).toEqual(["One", "Two"]);
  });

  it("say what confirming replaces and how the choice is kept", () => {
    expect(replaceNote(stored({ source: "user" }), candidate)).toBe("Replaces the lyrics edited by hand.");
    expect(replaceNote(stored({ source: "lrclib" }), candidate)).toBe("Replaces the lyrics from LRCLIB.");
    expect(replaceNote(stored({ source: "embedded" }), candidate)).toContain("file’s tags");
    expect(replaceNote(stored({ status: "instrumental" }), candidate)).toContain("instrumental");
    expect(replaceNote(stored({ status: "unknown", source: null }), candidate)).toBe("The song has no lyrics yet.");
    expect(replaceNote(undefined, candidate)).toBe("The song has no lyrics yet.");
    expect(replaceNote(stored({}), { current: true })).toContain("keeps them with this timing");
    expect(keepNote(candidate)).toContain("can’t be shared back");
    expect(keepNote({ source: "embedded" })).not.toContain("shared");
  });
});
