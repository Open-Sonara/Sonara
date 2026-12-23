import { describe, expect, it } from "vitest";
import { collapsedControls, controlsWidth, isHiRes, qualityShort } from "./bar-layout";

const all = { video: false, devices: true };

describe("the player bar's controls", () => {
  it("need 342 px with everything in the row (and 36 more with a music video)", () => {
    expect(controlsWidth(new Set(), all)).toBe(342);
    expect(controlsWidth(new Set(), { video: true, devices: true })).toBe(378);
    expect(controlsWidth(new Set(), { video: false, devices: false })).toBe(300);
  });

  it("move the less-used ones into More in a fixed order as the space shrinks", () => {
    expect([...collapsedControls(400, all)]).toEqual([]);
    expect([...collapsedControls(342, all)]).toEqual([]);
    expect([...collapsedControls(330, all)]).toEqual(["now-playing"]);
    expect([...collapsedControls(290, all)]).toEqual(["now-playing", "fullscreen"]);
    expect([...collapsedControls(250, all)]).toEqual(["now-playing", "fullscreen", "devices"]);
    expect([...collapsedControls(220, all)]).toEqual(["now-playing", "fullscreen", "devices", "volume-slider"]);
    // Lyrics, Queue, Mute and More always stay.
    expect(controlsWidth(collapsedControls(10, all), all)).toBe(4 * 32 + 4 + 2 * 10 + 0 + 0);
  });

  it("skip what isn't there, and collapse nothing before the width is known", () => {
    expect([...collapsedControls(290, { video: false, devices: false })]).toEqual(["now-playing"]);
    expect([...collapsedControls(140, { video: true, devices: false })]).toEqual(["now-playing", "fullscreen", "volume-slider", "video"]);
    expect(collapsedControls(Number.POSITIVE_INFINITY, all).size).toBe(0);
    expect(collapsedControls(0, all).size).toBe(0);
  });
});

describe("the Visualizer's button in the bar", () => {
  const withViz = { video: false, devices: true, visualizer: true };

  it("needs 36 px more, beside Full screen", () => {
    expect(controlsWidth(new Set(), withViz)).toBe(378);
    expect(controlsWidth(new Set(), { video: true, devices: true, visualizer: true })).toBe(414);
    expect(controlsWidth(new Set(["visualizer"]), withViz)).toBe(342);
  });

  it("is the last to move into More, and only when it's there", () => {
    expect([...collapsedControls(378, withViz)]).toEqual([]);
    expect([...collapsedControls(370, withViz)]).toEqual(["now-playing"]);
    expect([...collapsedControls(220, withViz)]).toEqual(["now-playing", "fullscreen", "devices", "volume-slider"]);
    expect([...collapsedControls(180, withViz)]).toEqual(["now-playing", "fullscreen", "devices", "volume-slider", "visualizer"]);
    expect([...collapsedControls(330, all)]).toEqual(["now-playing"]);
    expect(controlsWidth(collapsedControls(10, withViz), withViz)).toBe(controlsWidth(collapsedControls(10, all), all));
  });

  it("leaves Full screen in the row beside it in a 1280 px window (about 350 px for these controls)", () => {
    expect([...collapsedControls(350, withViz)]).toEqual(["now-playing"]);
  });

  it("stays in the row at the narrowest bar (a 768 px window leaves about 200 px for these controls)", () => {
    expect(collapsedControls(200, withViz).has("visualizer")).toBe(false);
    expect(controlsWidth(collapsedControls(200, withViz), withViz)).toBe(188);
    expect(collapsedControls(200, { video: true, devices: true, visualizer: true }).has("visualizer")).toBe(false);
  });
});

describe("the quality chip", () => {
  it("is the short form, never with units or notes", () => {
    expect(qualityShort({ codec: "flac", lossless: true, transcoded: false, sample_rate_hz: 44_100, bitrate_kbps: 900, bit_depth: 16 })).toBe("FLAC 16/44.1");
    expect(qualityShort({ codec: "flac", lossless: true, transcoded: false, sample_rate_hz: 96_000, bitrate_kbps: 2800, bit_depth: 24 })).toBe("FLAC 24/96");
    expect(qualityShort({ codec: "flac", lossless: true, transcoded: false, sample_rate_hz: 48_000, bitrate_kbps: 900 })).toBe("FLAC 48");
    expect(qualityShort({ codec: "mp3", lossless: false, transcoded: false, sample_rate_hz: 44_100, bitrate_kbps: 320 })).toBe("MP3 320");
    expect(qualityShort({ codec: "opus", lossless: false, transcoded: true, sample_rate_hz: 48_000, bitrate_kbps: 160 })).toBe("Opus 160");
  });

  it("knows hi-res", () => {
    expect(isHiRes({ lossless: true, transcoded: false, sample_rate_hz: 96_000, bit_depth: 24 })).toBe(true);
    expect(isHiRes({ lossless: true, transcoded: false, sample_rate_hz: 44_100, bit_depth: 16 })).toBe(false);
    expect(isHiRes({ lossless: true, transcoded: true, sample_rate_hz: 96_000, bit_depth: 24 })).toBe(false);
  });
});
