import { describe, expect, it } from "vitest";
import { DEFAULT_LYRICS_PREFS, artworkColor, contrast, hexToRgb, readLyricsPrefs, readableColors } from "./lyrics-display";

describe("readLyricsPrefs", () => {
  it("falls back to the defaults for missing or invalid values", () => {
    expect(readLyricsPrefs(null)).toEqual(DEFAULT_LYRICS_PREFS);
    expect(readLyricsPrefs({ lyrics: { open_in: "window", size: "huge", color: "red", dim_past: "yes" } })).toEqual(DEFAULT_LYRICS_PREFS);
  });

  it("keeps the listener's choices", () => {
    const prefs = readLyricsPrefs({
      lyrics: { open_in: "page", background: "custom", color: "#AA3344", size: "xl", align: "center", dim_past: false, auto_scroll: false, word_highlight: false, estimate_words: true },
    });
    expect(prefs).toEqual({
      open_in: "page",
      background: "custom",
      color: "#aa3344",
      size: "xl",
      align: "center",
      dim_past: false,
      auto_scroll: false,
      word_highlight: false,
      estimate_words: true,
    });
  });
});

describe("readableColors", () => {
  it("darkens a light background under white text until the current line reads at 4.5:1", () => {
    const { background, text } = readableColors(hexToRgb("#d94f4f"));
    expect(text).toBe("light");
    expect(contrast(hexToRgb(background), [255, 255, 255])).toBeGreaterThanOrEqual(4.5);
  });

  it("uses dark text on a pale background", () => {
    const { background, text } = readableColors(hexToRgb("#f2e6c9"));
    expect(text).toBe("dark");
    expect(contrast(hexToRgb(background), [0, 0, 0])).toBeGreaterThanOrEqual(4.5);
  });
});

describe("artworkColor", () => {
  const pixels = (colors: [number, number, number][], each: number) => colors.flatMap((c) => Array.from({ length: each }, () => [...c, 255])).flat();

  it("prefers the artwork's colour over a black border", () => {
    const [r, g, b] = artworkColor(pixels([[0, 0, 0], [200, 40, 40]], 50));
    expect(r).toBeGreaterThan(150);
    expect(g).toBeLessThan(80);
    expect(b).toBeLessThan(80);
  });

  it("falls back to the average for a grey image", () => {
    expect(artworkColor(pixels([[120, 120, 120]], 10))).toEqual([120, 120, 120]);
  });
});
