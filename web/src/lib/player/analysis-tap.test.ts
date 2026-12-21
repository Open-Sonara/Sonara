import { afterEach, describe, expect, it, vi } from "vitest";
import { analysisSource, analysisSupport, NO_SOUND_PROCESSING, onAnalysisSource, setAnalysisSource, type AnalysisTap } from "./analysis-tap";
import { chooseSoundProcessing } from "./sound";
import { spectrumSupport } from "./spectrum";

const tap = { context: { sampleRate: 48_000 }, node: {} } as unknown as AnalysisTap;

function pretend(userAgent: string | null) {
  if (userAgent === null) vi.restoreAllMocks();
  else vi.spyOn(navigator, "userAgent", "get").mockReturnValue(userAgent);
}

describe("the analysis tap", () => {
  afterEach(() => {
    setAnalysisSource(null);
    vi.unstubAllGlobals();
    chooseSoundProcessing(false);
  });

  it("hands out the bus and tells who listens", () => {
    const heard = vi.fn();
    const stop = onAnalysisSource(heard);
    setAnalysisSource(tap);
    expect(analysisSource()).toBe(tap);
    expect(analysisSupport()).toEqual({ state: "ready", reason: null });
    setAnalysisSource(null, "Web Audio couldn’t start.");
    expect(analysisSource()).toBeNull();
    expect(analysisSupport()).toEqual({ state: "unavailable", reason: "Web Audio couldn’t start." });
    expect(heard).toHaveBeenCalledTimes(2);
    stop();
    setAnalysisSource(tap);
    expect(heard).toHaveBeenCalledTimes(2);
  });

  it("keeps a listener that throws away from the audio engine and from the others", () => {
    const after = vi.fn();
    const stops = [
      onAnalysisSource(() => {
        throw new Error("broken visualizer");
      }),
      onAnalysisSource(after),
    ];
    expect(() => setAnalysisSource(tap)).not.toThrow();
    expect(after).toHaveBeenCalledOnce();
    for (const stop of stops) stop();
  });

  it("says why there is nothing", () => {
    // jsdom has no Web Audio.
    expect(analysisSupport().state).toBe("unavailable");
    vi.stubGlobal("AudioContext", class {});
    expect(analysisSupport()).toEqual({ state: "pending", reason: null });
  });

  it("gives the reason on iPhone and iPad instead of waiting forever", () => {
    vi.stubGlobal("AudioContext", class {});
    pretend("Mozilla/5.0 (iPhone; CPU iPhone OS 27_1 like Mac OS X) AppleWebKit/605.1.15");
    expect(analysisSupport()).toEqual({ state: "unavailable", reason: NO_SOUND_PROCESSING });
    expect(spectrumSupport().state).toBe("unavailable");
    expect(spectrumSupport().reason).toContain("iPhone and iPad");
    // With sound processing chosen on the device, the graph starts with the first play, as elsewhere.
    chooseSoundProcessing(true);
    expect(analysisSupport()).toEqual({ state: "pending", reason: null });
    expect(spectrumSupport()).toEqual({ state: "pending", reason: null });
  });
});
