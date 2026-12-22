import { describe, expect, it } from "vitest";
import { captureFileName, clipBitrate, clipBytes, clipFormats, clipMemoryLimit, fitSize, isChromium, ownSize, recordedAs, screenSize, withoutFor } from "./formats";

describe("sizes", () => {
  it("takes the screen in real pixels, within 8K", () => {
    expect(screenSize({ width: 1440, height: 900 }, 2)).toMatchObject({ id: "screen", width: 2880, height: 1800 });
    expect(screenSize({ width: 5000, height: 3000 }, 2)).toMatchObject({ width: 8192, height: 4915 });
    expect(screenSize(null, 1)).toBeNull();
  });

  it("keeps the shape and makes video sizes even", () => {
    expect(fitSize(4000, 2000, 3840, true)).toEqual({ width: 3840, height: 1920 });
    expect(fitSize(1281, 721, 3840, true)).toEqual({ width: 1280, height: 720 });
  });

  it("checks a size of one's own", () => {
    expect(ownSize(3000, 2000, 8192)).toEqual({ width: 3000, height: 2000 });
    expect(ownSize(9000, 2000, 8192)).toHaveProperty("error");
    expect(ownSize(10, 2000, 8192)).toHaveProperty("error");
  });
});

describe("clip formats", () => {
  const chrome = (mime: string) => /mp4|webm/.test(mime);
  const firefox = (mime: string) => mime.startsWith("video/webm");

  it("offers only what the browser records, transparency only with VP8 or VP9 in Chromium", () => {
    const inChrome = clipFormats({ isTypeSupported: chrome }, true);
    expect(inChrome.map((f) => f.id)).toEqual(["mp4", "webm-vp9", "webm-vp8"]);
    expect(inChrome.filter((f) => f.transparent).map((f) => f.id)).toEqual(["webm-vp9", "webm-vp8"]);
    const inFirefox = clipFormats({ isTypeSupported: firefox }, false);
    expect(inFirefox.map((f) => f.id)).toEqual(["webm-vp9", "webm-vp8"]);
    expect(inFirefox.some((f) => f.transparent)).toBe(false);
    expect(clipFormats(null, true)).toEqual([]);
    expect(clipFormats({ isTypeSupported: () => { throw new Error("no"); } }, true)).toEqual([]);
  });

  it("believes what was recorded, not what was asked (R23)", () => {
    const vp9 = clipFormats({ isTypeSupported: chrome }, true).find((f) => f.id === "webm-vp9")!;
    expect(recordedAs("video/webm;codecs=vp9", vp9)).toEqual({ extension: "webm", transparent: true, changed: false });
    expect(recordedAs("video/webm;codecs=avc1", vp9).transparent).toBe(false);
    expect(recordedAs("video/mp4;codecs=avc1", vp9)).toMatchObject({ extension: "mp4", transparent: false, changed: true });
  });

  it("knows Chromium from its brands or its string", () => {
    expect(isChromium({ userAgentData: { brands: [{ brand: "Chromium" }] } })).toBe(true);
    expect(isChromium({ userAgent: "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/159.0 Safari/537.36" })).toBe(true);
    expect(isChromium({ userAgent: "Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 CriOS/159.0 Mobile Safari/604.1" })).toBe(false);
    expect(isChromium({ userAgent: "Mozilla/5.0 (X11; Linux) Gecko/20100101 Firefox/162.0" })).toBe(false);
  });

  it("guards the memory", () => {
    expect(clipMemoryLimit(8)).toBe(1024 * 1024 * 1024);
    expect(clipMemoryLimit(1)).toBe(256 * 1024 * 1024);
    expect(clipMemoryLimit(undefined)).toBe(512 * 1024 * 1024);
    expect(clipBytes(3840, 2160, 60, 60)).toBeGreaterThan(clipBytes(1920, 1080, 30, 10));
  });

  it("lets the person trade detail for a smaller file", () => {
    expect(clipBitrate(1920, 1080, 30)).toBe(clipBitrate(1920, 1080, 30, "standard"));
    expect(clipBitrate(1920, 1080, 30, "high")).toBe(2 * clipBitrate(1920, 1080, 30));
    expect(clipBitrate(1920, 1080, 30, "small")).toBeLessThan(clipBitrate(1920, 1080, 30));
    expect(clipBytes(1920, 1080, 30, 10, "high")).toBeGreaterThan(clipBytes(1920, 1080, 30, 10));
    // Within what encoders take.
    expect(clipBitrate(320, 180, 24, "small")).toBe(1_000_000);
    expect(clipBitrate(7680, 4320, 60, "high")).toBe(60_000_000);
  });
});

describe("what stays out", () => {
  it("leaves out what isn't ticked", () => {
    expect(withoutFor({ trackInfo: true, cover: false, lyrics: false, video: false })).toEqual(["artwork", "lyrics", "video"]);
    expect(withoutFor({ trackInfo: false, cover: true, lyrics: true, video: true })).toEqual(["track-info"]);
  });

  it("names files after the song without characters file systems refuse", () => {
    const when = new Date(2026, 11, 21, 9, 5, 7);
    expect(captureFileName("Night: Part 1/2", "png", when)).toBe("Night Part 1 2 2026-12-21 09.05.07.png");
    expect(captureFileName(null, "webm", when)).toBe("Visualizer 2026-12-21 09.05.07.webm");
  });
});
