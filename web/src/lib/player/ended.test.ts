import { describe, expect, it } from "vitest";
import { endedWithoutPlaying } from "./ended";

describe("endedWithoutPlaying", () => {
  it("treats a long track that never got going as a decode failure", () => {
    expect(endedWithoutPlaying(180, 0, 0, false)).toBe(true);
    expect(endedWithoutPlaying(180, 0.4, 0.4, false)).toBe(true);
  });

  it("treats a track that played as finished, even when the browser reports 0 at the end (Ogg/Opus in Chrome)", () => {
    expect(endedWithoutPlaying(117.8, 0, 117.76, false)).toBe(false);
    expect(endedWithoutPlaying(117.8, 117.8, 117.8, false)).toBe(false);
  });

  it("leaves short tracks, unknown durations and parts of a compilation alone", () => {
    expect(endedWithoutPlaying(3, 0, 0, false)).toBe(false);
    expect(endedWithoutPlaying(Number.NaN, 0, 0, false)).toBe(false);
    expect(endedWithoutPlaying(180, 0, 0, true)).toBe(false);
  });
});
