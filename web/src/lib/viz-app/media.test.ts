import { describe, expect, it } from "vitest";
import type { Lyrics } from "@/lib/api/types";
import { ambientInsets, besideVideo, lyricsCredit, stageFonts, stageLyrics } from "./media";

const lyrics = (over: Partial<Lyrics> = {}): Lyrics =>
  ({
    track_id: "t",
    status: "found",
    source: "lrclib",
    synced: true,
    word_synced: true,
    lines: [
      { time_ms: 1000, text: "first line", words: [{ time_ms: 1000, end_ms: 1400, text: "first " }, { time_ms: 1500, end_ms: null, text: "line" }] },
      { time_ms: 4000, text: "timed as a whole", words: [] },
      { time_ms: 30_000, text: "after a pause", words: [] },
    ],
    plain: "first line\ntimed as a whole\nafter a pause",
    offset_ms: 250,
    ...over,
  }) as Lyrics;

const ON = { word_highlight: true, estimate_words: false };

describe("lyrics for the picture", () => {
  it("are in the engine's shape, with the song's offset and the credit", () => {
    const staged = stageLyrics(lyrics(), ON)!;
    expect(staged).toMatchObject({ synced: true, offsetMs: 250, credit: "Lyrics: LRCLIB" });
    expect(staged.lines[0]).toEqual({
      start_ms: 1000,
      end_ms: 3000,
      text: "first line",
      words: [
        { start_ms: 1000, end_ms: 1400, text: "first " },
        { start_ms: 1500, end_ms: 3000, text: "line" },
      ],
      estimated: false,
    });
    // A line without words has no end of its own: a long pause after it stays a pause.
    expect(staged.lines[1]).toMatchObject({ start_ms: 4000, end_ms: null, words: null, estimated: false });
  });

  it("estimate words only when the person wants that, and say so", () => {
    const staged = stageLyrics(lyrics(), { word_highlight: true, estimate_words: true })!;
    expect(staged.lines[1].estimated).toBe(true);
    expect(staged.lines[1].words!.map((w) => w.text).join("")).toBe("timed as a whole");
    expect(staged.lines[0].estimated).toBe(false);
    // The estimate takes as long as the words, not the whole pause.
    expect(staged.lines[2].end_ms! - staged.lines[2].start_ms).toBeLessThan(3000);
    expect(stageLyrics(lyrics(), { word_highlight: false, estimate_words: true })!.lines.every((l) => !l.words && !l.estimated)).toBe(true);
  });

  it("without timing are a page of text, and nothing is nothing", () => {
    expect(stageLyrics(lyrics({ synced: false, lines: [] }), ON)).toEqual({ synced: false, lines: [], plain: "first line\ntimed as a whole\nafter a pause", offsetMs: 0, credit: "Lyrics: LRCLIB" });
    expect(stageLyrics(lyrics({ status: "instrumental" }), ON)).toBeNull();
    expect(stageLyrics(lyrics({ synced: false, lines: [], plain: "  " }), ON)).toBeNull();
    expect(stageLyrics(null, ON)).toBeNull();
  });

  it("credit the sources that ask for it", () => {
    expect(lyricsCredit({ source: "lrcred" })).toBe("Lyrics: lrc.red");
    expect(lyricsCredit({ source: "lrclib_original" })).toBe("Lyrics: LRCLIB");
    expect(lyricsCredit({ source: "user" })).toBeNull();
    expect(lyricsCredit({ source: "embedded" })).toBeNull();
  });
});

describe("the picture beside an embedded player", () => {
  const overlap = (a: { x: number; y: number; width: number; height: number }, b: typeof a) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

  it("stands beside it on wide screens and below on tall ones, never over it", () => {
    for (const [w, h] of [
      [1920, 1080],
      [1280, 720],
      [800, 1200],
      [390, 844],
      [2560, 1080],
    ]) {
      const { video, stage } = besideVideo(w, h);
      expect(video.width / video.height).toBeCloseTo(16 / 9);
      expect(video.width).toBeGreaterThanOrEqual(356);
      expect(video.x + video.width).toBeLessThanOrEqual(w + 0.01);
      expect(video.y + video.height).toBeLessThanOrEqual(h + 0.01);
      expect(stage).not.toBeNull();
      expect(overlap(video, stage!)).toBe(false);
      expect(stage!.x + stage!.width).toBeLessThanOrEqual(w + 0.01);
    }
    expect(besideVideo(1920, 1080).stage!.x).toBeGreaterThan(besideVideo(1920, 1080).video.width);
    expect(besideVideo(390, 844).stage!.y).toBeGreaterThan(besideVideo(390, 844).video.height);
  });

  it("leaves the player alone when there is no room for both", () => {
    expect(besideVideo(500, 300).stage).toBeNull();
    expect(besideVideo(320, 300).stage).toBeNull();
  });
});

describe("ambient mode", () => {
  it("moves things a little every few minutes, never far", () => {
    const seen = new Set<string>();
    for (let minute = 0; minute < 120; minute += 1) {
      const insets = ambientInsets(minute * 60_000, { top: 0, right: 0, bottom: 0.1, left: 0 });
      for (const v of [insets.top, insets.right, insets.left]) expect(v).toBeLessThanOrEqual(0.024);
      expect(insets.bottom).toBeGreaterThanOrEqual(0.1);
      expect(insets.bottom).toBeLessThanOrEqual(0.124);
      seen.add(JSON.stringify(insets));
    }
    expect(seen.size).toBeGreaterThan(5);
    expect(ambientInsets(0)).toEqual(ambientInsets(60_000));
  });
});

describe("fonts", () => {
  it("are family lists a canvas understands", async () => {
    const fonts = await stageFonts(document.body, 10);
    expect(fonts.display).not.toContain("var(");
    expect(fonts.body.length).toBeGreaterThan(0);
  });
});
