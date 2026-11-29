import { describe, expect, it } from "vitest";
import type { LyricsLine } from "@/lib/api/types";
import { estimateWords, exactWords, lineWordTimings, splitWords, wordFill, wordsOf } from "./lyrics";

const line = (time_ms: number, text: string, words: LyricsLine["words"] = []): LyricsLine => ({ time_ms, text, words });

describe("exactWords", () => {
  it("gives every word an end: its own, the next word's start, or the next line (at most 1.5 s)", () => {
    const words = exactWords(
      line(1000, "One two three", [
        { time_ms: 1000, end_ms: 1300, text: "One " },
        { time_ms: 1500, end_ms: null, text: "two " },
        { time_ms: 1900, end_ms: null, text: "three" },
      ]),
      2500,
    );
    expect(words).toEqual([
      { text: "One ", start: 1000, end: 1300 },
      { text: "two ", start: 1500, end: 1900 },
      { text: "three", start: 1900, end: 2500 },
    ]);
    const last = exactWords(line(0, "Hey", [{ time_ms: 0, end_ms: null, text: "Hey" }]), null);
    expect(last[0].end).toBe(1500);
  });

  it("copes with lyrics cached before word timings existed", () => {
    expect(wordsOf({ time_ms: 0, text: "Old" } as LyricsLine)).toEqual([]);
  });
});

describe("splitWords", () => {
  it("keeps spaces and punctuation with the word before, so the words join into the line", () => {
    for (const text of ["Hello, world!", "(Oh) yeah — again", "  leading space", "你好世界", "¿Qué tal?"]) {
      const parts = splitWords(text);
      expect(parts.join("")).toBe(text);
      expect(parts.length).toBeGreaterThan(0);
    }
    expect(splitWords("Hello, world!")).toEqual(["Hello, ", "world!"]);
    expect(splitWords("(Oh) yeah")).toEqual(["(Oh) ", "yeah"]);
  });
});

describe("estimateWords", () => {
  it("sings the line at a steady pace inside the gap before the next line, longer words for longer", () => {
    const words = estimateWords(line(10_000, "I see a lighthouse"), 20_000);
    expect(words.map((w) => w.text).join("")).toBe("I see a lighthouse");
    expect(words[0].start).toBe(10_000);
    const sung = words[words.length - 1].end - words[0].start;
    expect(sung).toBeGreaterThanOrEqual(500);
    expect(sung).toBeLessThan(10_000 * 0.92);
    const long = words[3].end - words[3].start;
    expect(long).toBeGreaterThan(words[1].end - words[1].start);
    // A short gap squeezes the estimate into it.
    const squeezed = estimateWords(line(0, "Many words in very little time here"), 1000);
    expect(squeezed[squeezed.length - 1].end).toBeLessThanOrEqual(920);
  });
});

describe("lineWordTimings", () => {
  const timed = line(0, "a b", [
    { time_ms: 0, end_ms: 200, text: "a " },
    { time_ms: 200, end_ms: 400, text: "b" },
  ]);
  it("follows the listener's choices", () => {
    expect(lineWordTimings(timed, 1000, { word_highlight: true, estimate_words: false })?.estimated).toBe(false);
    expect(lineWordTimings(line(0, "a b"), 1000, { word_highlight: true, estimate_words: false })).toBeNull();
    expect(lineWordTimings(line(0, "a b"), 1000, { word_highlight: true, estimate_words: true })?.estimated).toBe(true);
    expect(lineWordTimings(line(0, ""), 1000, { word_highlight: true, estimate_words: true })).toBeNull();
    expect(lineWordTimings(timed, 1000, { word_highlight: false, estimate_words: true })).toBeNull();
  });
});

describe("wordFill", () => {
  it("is how much of the word has been sung", () => {
    expect(wordFill({ start: 1000, end: 2000 }, 500)).toBe(0);
    expect(wordFill({ start: 1000, end: 2000 }, 1500)).toBe(0.5);
    expect(wordFill({ start: 1000, end: 2000 }, 2500)).toBe(1);
    expect(wordFill({ start: 1000, end: 1000 }, 1000)).toBe(0);
  });
});
