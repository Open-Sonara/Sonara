import { describe, expect, it } from "vitest";
import type { Lyrics } from "@/lib/api/types";
import {
  clearFrom,
  compensate,
  counts,
  docFromLyrics,
  docFromText,
  firstUnmarked,
  markEnd,
  markStart,
  measuredLatency,
  nudge,
  previewLines,
  resumeAt,
  retext,
  shiftAll,
  stamp,
  toLrc,
  type Cursor,
  type SyncDoc,
} from "./sync";

const text = "Over the ridge\n\n  The sky   turns green  \n";

describe("documents", () => {
  it("makes one line per non-empty line, words keeping their spaces", () => {
    const doc = docFromText(text);
    expect(doc.lines.map((l) => l.text)).toEqual(["Over the ridge", "The sky turns green"]);
    expect(doc.lines[0].words.map((w) => w.text)).toEqual(["Over ", "the ", "ridge"]);
    expect(counts(doc)).toEqual({ lines: 2, linesMarked: 0, words: 7, wordsMarked: 0 });
  });

  it("starts from stored lyrics with their timings, and keeps times of unchanged lines when the text is edited", () => {
    const lyrics = {
      synced: true,
      plain: "x",
      lines: [
        { time_ms: 500, text: "Over the ridge", words: [{ time_ms: 500, end_ms: 900, text: "Over " }, { time_ms: 900, end_ms: null, text: "the " }, { time_ms: 1100, end_ms: 1500, text: "ridge" }] },
        { time_ms: 2000, text: "The sky turns green", words: [] },
      ],
    } as unknown as Lyrics;
    const doc = docFromLyrics(lyrics);
    expect(doc.lines[0].words[0]).toEqual({ text: "Over ", start: 500, end: 900 });
    expect(doc.lines[1].start).toBe(2000);
    expect(doc.lines[1].words[0].start).toBeNull();
    const edited = retext(doc, "Over the ridge\nA new line\nThe sky turns green");
    expect(edited.lines.map((l) => l.start)).toEqual([500, null, 2000]);
    expect(docFromLyrics({ synced: false, plain: "a\nb", lines: [] } as unknown as Lyrics).lines).toHaveLength(2);
    // The timing correction people see is built in (saving resets it).
    const shifted = docFromLyrics({ ...lyrics, offset_ms: 250 } as Lyrics);
    expect(shifted.lines[0].words[0]).toEqual({ text: "Over ", start: 750, end: 1150 });
    expect(shifted.lines[1].start).toBe(2250);
  });
});

describe("marking", () => {
  it("marks lines one press at a time", () => {
    let doc: SyncDoc = docFromText(text);
    let cursor: Cursor = firstUnmarked(doc, "lines");
    ({ doc, cursor } = markStart(doc, cursor, 480.4, "lines", "tap"));
    ({ doc, cursor } = markStart(doc, cursor, 2010, "lines", "tap"));
    expect(doc.lines.map((l) => l.start)).toEqual([480, 2010]);
    expect(cursor.line).toBe(2);
    expect(toLrc(doc, "lines")).toBe("[00:00.48]Over the ridge\n[00:02.01]The sky turns green");
  });

  it("taps words: each word ends where the next starts, within a line", () => {
    let doc = docFromText("Over the ridge\nGreen");
    let cursor = firstUnmarked(doc, "words");
    for (const t of [500, 900, 1100]) ({ doc, cursor } = markStart(doc, cursor, t, "words", "tap"));
    ({ doc, cursor } = markStart(doc, cursor, 3000, "words", "tap"));
    expect(doc.lines[0].words.map((w) => [w.start, w.end])).toEqual([[500, 900], [900, 1100], [1100, null]]);
    expect(doc.lines[0].start).toBe(500);
    expect(doc.lines[1].start).toBe(3000);
    expect(toLrc(doc, "words")).toBe("[00:00.50]<00:00.50>Over <00:00.90>the <00:01.10>ridge\n[00:03.00]<00:03.00>Green");
  });

  it("holds words: letting go marks the end, and a gap before the next word gets a closing time", () => {
    let doc = docFromText("Hello world");
    let cursor = firstUnmarked(doc, "words");
    ({ doc, cursor } = markStart(doc, cursor, 1000, "words", "hold"));
    doc = markEnd(doc, { line: 0, word: 0 }, 1300);
    ({ doc, cursor } = markStart(doc, cursor, 1600, "words", "hold"));
    doc = markEnd(doc, { line: 0, word: 1 }, 2200);
    expect(toLrc(doc, "words")).toBe("[00:01.00]<00:01.00>Hello <00:01.30><00:01.60>world<00:02.20>");
    expect(cursor.line).toBe(1);
  });

  it("syncs again from a line, nudges and shifts", () => {
    let doc = docFromText("a b\nc d\ne f");
    let cursor = firstUnmarked(doc, "lines");
    for (const t of [1000, 5000, 9000]) ({ doc, cursor } = markStart(doc, cursor, t, "lines", "tap"));
    expect(resumeAt(doc, 2)).toBe(2000);
    const cleared = clearFrom(doc, 1);
    expect(cleared.doc.lines.map((l) => l.start)).toEqual([1000, null, null]);
    expect(cleared.cursor).toEqual({ line: 1, word: 0 });
    expect(nudge(doc, 1, null, -250).lines[1].start).toBe(4750);
    expect(shiftAll(doc, 100).lines.map((l) => l.start)).toEqual([1100, 5100, 9100]);
    expect(nudge(doc, 0, null, -5000).lines[0].start).toBe(0); // never before the song starts
  });

  it("previews as lyrics lines", () => {
    let doc = docFromText("Hi there");
    let cursor = firstUnmarked(doc, "words");
    ({ doc, cursor } = markStart(doc, cursor, 100, "words", "tap"));
    expect(previewLines(doc, "words")[0].words).toEqual([]); // not every word marked yet
    ({ doc } = markStart(doc, cursor, 400, "words", "tap"));
    expect(previewLines(doc, "words")[0].words.map((w) => w.time_ms)).toEqual([100, 400]);
  });
});

describe("timing helpers", () => {
  it("formats stamps", () => {
    expect(stamp(0)).toBe("[00:00.00]");
    expect(stamp(61_255)).toBe("[01:01.26]");
    expect(stamp(5_000, true)).toBe("<00:05.00>");
  });

  it("takes the delay off a mark, scaled by the playback speed", () => {
    expect(compensate(10_000, 200, 1)).toBe(9800);
    expect(compensate(10_000, 200, 0.5)).toBe(9900);
    expect(compensate(100, 200, 1)).toBe(0);
  });

  it("measures the delay as the median of taps after the warm-up", () => {
    const clicks = [1000, 1700, 2400, 3100, 3800, 4500];
    const taps = [1300, 1900, 2620, 3290, 4010, 4700];
    expect(measuredLatency(clicks, taps)).toBe(205);
    expect(measuredLatency(clicks, [1300, 1900])).toBeNull();
  });
});
