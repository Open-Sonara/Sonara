import { describe, expect, it } from "vitest";
import { bandEdges, groupBands, readSpectrum, setSpectrumSource, SPECTRUM_BANDS, spectrumSupport } from "./spectrum";

describe("spectrum bands", () => {
  it("are 64 log-spaced, strictly increasing ranges of bins inside the data", () => {
    const edges = bandEdges(1024, 48_000);
    expect(edges).toHaveLength(SPECTRUM_BANDS + 1);
    for (let i = 1; i < edges.length; i += 1) expect(edges[i]).toBeGreaterThan(edges[i - 1]);
    expect(edges[0]).toBeGreaterThanOrEqual(1);
    expect(edges[edges.length - 1]).toBeLessThanOrEqual(1024);
    // Log spacing: the top band covers far more bins than the bottom one.
    expect(edges[64] - edges[63]).toBeGreaterThan(edges[1] - edges[0]);
    // About 16 kHz at the top.
    expect(Math.round((edges[64] / 1024) * 24_000)).toBeGreaterThan(15_000);
  });

  it("squeeze into small analysers", () => {
    const edges = bandEdges(80, 44_100);
    expect(edges[edges.length - 1]).toBeLessThanOrEqual(80);
    for (let i = 1; i < edges.length; i += 1) expect(edges[i]).toBeGreaterThan(edges[i - 1]);
  });

  it("take the loudest bin of each band", () => {
    const data = new Uint8Array(16).map((_, i) => i * 10);
    expect(groupBands(data, [0, 4, 8, 16])).toEqual([30, 70, 150]);
    expect(groupBands([300, -4], [0, 1, 2])).toEqual([255, 0]);
  });

  it("are only read from a real analyser", () => {
    setSpectrumSource(null, "No Web Audio here.");
    expect(readSpectrum()).toBeNull();
    expect(spectrumSupport()).toEqual({ state: "unavailable", reason: "No Web Audio here." });
    const analyser = {
      frequencyBinCount: 1024,
      context: { sampleRate: 48_000 },
      getByteFrequencyData: (buffer: Uint8Array) => buffer.fill(200),
    } as unknown as AnalyserNode;
    setSpectrumSource(analyser);
    expect(spectrumSupport().state).toBe("ready");
    const bins = readSpectrum()!;
    expect(bins).toHaveLength(64);
    expect(bins.every((b) => b === 200)).toBe(true);
    setSpectrumSource(null);
  });
});
