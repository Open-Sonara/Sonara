import { describe, expect, it } from "vitest";
import type { EqBand } from "@/lib/api/types";
import {
  DEFAULT_EQ,
  GRAPHIC_FREQS,
  autoGainDb,
  bandResponseDb,
  biquadParams,
  formatDb,
  formatFreq,
  graphicBands,
  graphicGains,
  isGraphicLayout,
  newBand,
  parseApoText,
  parseEqFile,
  parseEqImport,
  peakDb,
  planDeckEq,
  readChain,
  readEqSettings,
  responseDb,
  sameChain,
  toApoText,
  toEqFile,
  withType,
} from "./eq";

const peak = (freq: number, gain: number, q = 1): EqBand => ({ type: "peaking", freq, gain, q, enabled: true });
const FS = 48_000;

describe("graphic and parametric are one model", () => {
  it("maps the 10 graphic gains onto shelf and peak bands and back", () => {
    const gains = [6, 5, 4, 2, 0, 0, 0, 0, 0, -3];
    const bands = graphicBands(gains);
    expect(bands).toHaveLength(10);
    expect(bands.map((b) => b.freq)).toEqual([...GRAPHIC_FREQS]);
    expect(bands[0].type).toBe("lowshelf");
    expect(bands[9].type).toBe("highshelf");
    expect(bands.slice(1, 9).every((b) => b.type === "peaking" && b.q === 1.1)).toBe(true);
    expect(graphicGains(bands)).toEqual(gains);
    expect(isGraphicLayout(DEFAULT_EQ.bands)).toBe(true);
  });

  it("isn't the graphic layout once a band moves, changes Q or is switched off", () => {
    const bands = graphicBands([]);
    expect(graphicGains(bands.map((b, i) => (i === 3 ? { ...b, freq: 260 } : b)))).toBeNull();
    expect(graphicGains(bands.map((b, i) => (i === 3 ? { ...b, q: 2 } : b)))).toBeNull();
    expect(graphicGains(bands.map((b, i) => (i === 3 ? { ...b, enabled: false } : b)))).toBeNull();
    expect(graphicGains(bands.map((b, i) => (i === 3 ? { ...b, gain: 18 } : b)))).toBeNull();
    expect(graphicGains(bands.slice(0, 9))).toBeNull();
  });

  it("reads stored settings, dropping what isn't valid", () => {
    expect(readEqSettings({ bands: [peak(1000, 3)], preamp_db: -3, enabled: false, auto_gain: true })).toEqual({ bands: [peak(1000, 3)], preamp_db: -3, enabled: false, auto_gain: true });
    expect(readEqSettings({ bands: [{ type: "bandpass", freq: 100 }] })).toBeNull();
    expect(readEqSettings({ bands: Array.from({ length: 17 }, () => peak(100, 1)) })).toBeNull();
    expect(readEqSettings("nope")).toBeNull();
    // Out-of-range values are brought into range; a missing Q gets the type's usual one.
    expect(readChain({ bands: [{ type: "lowpass", freq: 5, gain: 0 }], preamp_db: 99 })).toEqual({ bands: [{ type: "lowpass", freq: 20, gain: 0, q: 0.71, enabled: true }], preamp_db: 12 });
  });

  it("puts a new band in the widest gap and keeps meaningful values when the type changes", () => {
    expect(newBand([]).freq).toBe(632); // the middle of 20 Hz–20 kHz on a log scale
    const added = newBand([peak(100, 0), peak(10_000, 0)]);
    expect(added.freq).toBeGreaterThan(100);
    expect(added.freq).toBeLessThan(10_000);
    expect(withType(peak(500, 4, 2), "notch")).toMatchObject({ type: "notch", gain: 0, q: 2 });
    expect(withType(peak(500, 4, 2), "lowpass")).toMatchObject({ type: "lowpass", gain: 0, q: 0.707 });
    expect(withType(peak(500, 4, 2), "highshelf")).toMatchObject({ type: "highshelf", gain: 4, q: 0.707 });
  });
});

describe("response (the Web Audio biquad formulas)", () => {
  it("gives a peak its gain at its frequency and nothing far away", () => {
    expect(bandResponseDb(peak(1000, 6), 1000, FS)).toBeCloseTo(6, 6);
    expect(bandResponseDb(peak(1000, -9, 4), 1000, FS)).toBeCloseTo(-9, 6);
    expect(Math.abs(bandResponseDb(peak(1000, 6, 2), 50, FS))).toBeLessThan(0.05);
  });

  it("shelves reach their gain at the far end and half of it at their frequency", () => {
    const low: EqBand = { type: "lowshelf", freq: 200, gain: 8, q: 0.71, enabled: true };
    expect(bandResponseDb(low, 20, FS)).toBeCloseTo(8, 1);
    expect(bandResponseDb(low, 200, FS)).toBeCloseTo(4, 6);
    expect(Math.abs(bandResponseDb(low, 15_000, FS))).toBeLessThan(0.05);
    const high: EqBand = { type: "highshelf", freq: 4000, gain: -6, q: 3, enabled: true };
    expect(bandResponseDb(high, 4000, FS)).toBeCloseTo(-3, 6);
    // Browsers give shelves a fixed slope: Q makes no difference.
    expect(bandResponseDb({ ...high, q: 0.5 }, 2500, FS)).toBeCloseTo(bandResponseDb(high, 2500, FS), 9);
  });

  it("passes and cuts like Butterworth filters at Q 0.707, and a notch removes its frequency", () => {
    const hp: EqBand = { type: "highpass", freq: 80, gain: 0, q: Math.SQRT1_2, enabled: true };
    expect(bandResponseDb(hp, 80, FS)).toBeCloseTo(-3.01, 2);
    expect(Math.abs(bandResponseDb(hp, 5000, FS))).toBeLessThan(0.01);
    const lp: EqBand = { type: "lowpass", freq: 8000, gain: 0, q: Math.SQRT1_2, enabled: true };
    expect(bandResponseDb(lp, 8000, FS)).toBeCloseTo(-3.01, 2);
    expect(Math.abs(bandResponseDb(lp, 30, FS))).toBeLessThan(0.01);
    expect(bandResponseDb({ type: "notch", freq: 1000, gain: 0, q: 5, enabled: true }, 1000, FS)).toBeLessThan(-100);
  });

  it("adds bands and preamps, skipping bands that are off", () => {
    const a = { bands: [peak(1000, 6)], preamp_db: -2 };
    const b = { bands: [peak(1000, 3), { ...peak(1000, 12), enabled: false }], preamp_db: 0 };
    expect(responseDb([a], 1000, FS)).toBeCloseTo(4, 6);
    expect(responseDb([a, b], 1000, FS)).toBeCloseTo(7, 6);
    expect(responseDb([a, null], 1000, FS)).toBeCloseTo(4, 6);
  });

  it("finds the highest boost for auto gain (preamps included)", () => {
    const chain = { bands: [peak(3000, 5, 4)], preamp_db: 0 };
    expect(peakDb([chain], FS)).toBeCloseTo(5, 3);
    expect(autoGainDb([chain], FS)).toBeCloseTo(-5, 2);
    expect(autoGainDb([{ ...chain, preamp_db: -6 }], FS)).toBe(0);
    expect(autoGainDb([{ bands: [peak(100, -6)], preamp_db: 0 }], FS)).toBe(0);
    // A song's EQ on top of the default: the boosts add up.
    expect(autoGainDb([chain, { bands: [peak(3000, 2, 4)], preamp_db: 0 }], FS)).toBeCloseTo(-7, 2);
  });
});

describe("what a deck plays", () => {
  const settings = { ...DEFAULT_EQ, bands: [peak(1000, 4)], preamp_db: -1 };
  const song = { mode: "layer" as const, bands: [peak(5000, 3)], preamp_db: 0 };

  it("plays the default, the song's EQ instead of it, or both in series; off bypasses everything", () => {
    expect(planDeckEq(settings, null)).toMatchObject({ mode: "default", defaultChain: { bands: settings.bands, preamp_db: -1 }, songChain: null, trimDb: 0 });
    expect(planDeckEq(settings, undefined).mode).toBe("default");
    expect(planDeckEq(settings, song)).toMatchObject({ mode: "layer", defaultChain: { preamp_db: -1 }, songChain: { bands: song.bands } });
    expect(planDeckEq(settings, { ...song, mode: "replace" })).toMatchObject({ mode: "replace", defaultChain: null, songChain: { bands: song.bands } });
    expect(planDeckEq({ ...settings, enabled: false }, song)).toEqual({ mode: "bypass", defaultChain: null, songChain: null, trimDb: 0 });
  });

  it("trims by the combined peak when auto gain is on", () => {
    const auto = { ...settings, preamp_db: 0, auto_gain: true };
    expect(planDeckEq(auto, null).trimDb).toBeCloseTo(-4, 1);
    expect(planDeckEq(auto, { ...song, mode: "replace" }).trimDb).toBeCloseTo(-3, 1);
    expect(planDeckEq(auto, song).trimDb).toBeLessThan(-4);
  });

  it("sends pass filters' Q in dB and keeps frequencies below Nyquist", () => {
    expect(biquadParams({ type: "lowpass", freq: 1000, gain: 5, q: Math.SQRT1_2, enabled: true }, FS)).toEqual({ type: "lowpass", frequency: 1000, Q: expect.closeTo(-3.0103, 3), gain: 0 });
    expect(biquadParams(peak(20_000, 3, 2), 32_000).frequency).toBeLessThan(16_000);
    expect(biquadParams({ type: "lowshelf", freq: 100, gain: 3, q: 4, enabled: true }, FS)).toMatchObject({ type: "lowshelf", gain: 3 });
  });
});

describe("Equalizer APO / AutoEq import", () => {
  const AUTOEQ = `Preamp: -6.2 dB
Filter 1: ON LSC Fc 105 Hz Gain 5.5 dB Q 0.70
Filter 2: ON PK Fc 1170 Hz Gain -2.3 dB Q 1.29
Filter 3: ON PK Fc 3150 Hz Gain 4.1 dB Q 2.50
Filter 4: ON HSC Fc 10000 Hz Gain -3.0 dB Q 0.70
Filter 5: OFF PK Fc 6000 Hz Gain 1.0 dB Q 3.00`;

  it("reads Preamp and Filter lines", () => {
    const result = parseApoText(AUTOEQ);
    expect(result.problems).toEqual([]);
    expect(result.notes).toEqual([]);
    expect(result.chain.preamp_db).toBe(-6.2);
    expect(result.chain.bands).toEqual([
      { type: "lowshelf", freq: 105, gain: 5.5, q: 0.707, enabled: true },
      { type: "peaking", freq: 1170, gain: -2.3, q: 1.29, enabled: true },
      { type: "peaking", freq: 3150, gain: 4.1, q: 2.5, enabled: true },
      { type: "highshelf", freq: 10000, gain: -3, q: 0.707, enabled: true },
      { type: "peaking", freq: 6000, gain: 1, q: 3, enabled: false },
    ]);
  });

  it("takes pass filters, notches, bandwidths, kHz and comments", () => {
    const result = parseApoText(`# made by hand
Filter: ON HP Fc 30 Hz
Filter: ON LPQ Fc 15 kHz Q 0.9
Filter: ON NO Fc 60 Hz Q 15
Filter: ON PK Fc 2000 Hz Gain 3 dB BW Oct 1.0`);
    expect(result.problems).toEqual([]);
    expect(result.chain.bands.map((b) => [b.type, b.freq, b.q])).toEqual([
      ["highpass", 30, 0.707],
      ["lowpass", 15000, 0.9],
      ["notch", 60, 15],
      ["peaking", 2000, 1.414],
    ]);
  });

  it("explains every line it leaves out, and notes what it changes", () => {
    const result = parseApoText(`Preamp: -3 dB
Device: Speakers
Filter 1: ON BP Fc 100 Hz Q 2
Filter 2: ON LS 12dB Fc 100 Hz Gain 3 dB
Filter 3: ON PK Gain 3 dB Q 1
Filter 4: ON PK Fc 10 Hz Gain 3 dB Q 1
Filter 5: ON PK Fc 100 Hz Gain 40 dB Q 1
Filter 6: ON PK Fc 100 Hz Q 1
Filter 7: ON LSC Fc 100 Hz Gain 4 dB Q 1.5
Filter 8: ON XYZ Fc 100 Hz
nonsense`);
    expect(result.problems.map((p) => p.line)).toEqual([2, 3, 4, 5, 6, 7, 8, 10, 11]);
    expect(result.problems[0].message).toMatch(/only Preamp and Filter lines.*“Device”/);
    expect(result.problems[1].message).toMatch(/band-pass/);
    expect(result.problems[2].message).toMatch(/fixed-slope shelves/);
    expect(result.problems[3].message).toMatch(/no frequency/);
    expect(result.problems[4].message).toMatch(/outside 20 Hz to 20 kHz/);
    expect(result.problems[5].message).toMatch(/gain 40 dB is outside ±24 dB/);
    expect(result.problems[6].message).toMatch(/needs a gain/);
    expect(result.problems[7].message).toMatch(/“XYZ” isn’t supported/);
    expect(result.problems[8].message).toMatch(/isn’t a Preamp or Filter line/);
    expect(result.notes).toEqual([{ line: 9, message: expect.stringMatching(/fixed slope \(Q 0\.71\), so its Q 1\.5 isn’t used/) }]);
    expect(result.chain.bands).toHaveLength(1);
    expect(result.chain.preamp_db).toBe(-3);
  });

  it("keeps 16 bands and a preamp within range", () => {
    const lines = Array.from({ length: 18 }, (_, i) => `Filter ${i + 1}: ON PK Fc ${100 + i * 100} Hz Gain 1 dB Q 1`);
    const result = parseApoText(`Preamp: -30 dB\n${lines.join("\n")}`);
    expect(result.chain.bands).toHaveLength(16);
    expect(result.problems.filter((p) => /up to 16 bands/.test(p.message))).toHaveLength(2);
    expect(result.chain.preamp_db).toBe(-24);
    expect(result.problems.some((p) => /preamp -30 dB is outside/.test(p.message))).toBe(true);
  });

  it("writes APO text that reads back the same", () => {
    const chain = { bands: [graphicBands([3])[0], peak(1234, -2.5, 1.8), { type: "highpass" as const, freq: 40, gain: 0, q: 0.9, enabled: false }], preamp_db: -4.5 };
    const text = toApoText(chain);
    expect(text).toContain("Filter 1: ON LSC Fc 32 Hz Gain 3 dB Q 0.71");
    expect(text).toContain("Filter 3: OFF HPQ Fc 40 Hz Q 0.9");
    const back = parseApoText(text);
    expect(back.problems).toEqual([]);
    expect(sameChain(back.chain, chain)).toBe(true);
  });
});

describe("Sonara's JSON files", () => {
  it("round-trips a curve with its name", () => {
    const chain = { bands: [peak(800, 2), { type: "notch" as const, freq: 50, gain: 0, q: 10, enabled: true }], preamp_db: -2 };
    const file = toEqFile(chain, "Studio");
    expect(JSON.parse(file)).toMatchObject({ format: "sonara-eq", version: 1, name: "Studio" });
    const back = parseEqImport(file);
    expect(back.problems).toEqual([]);
    expect(back.name).toBe("Studio");
    expect(sameChain(back.chain, chain)).toBe(true);
  });

  it("reports what isn't an equalizer file", () => {
    expect(parseEqFile("{ nope").problems[0].message).toMatch(/isn’t valid JSON/);
    expect(parseEqFile('{"name": "x"}').problems[0].message).toMatch(/no “bands” list/);
    const mixed = parseEqFile(JSON.stringify({ bands: [peak(100, 3), { type: "allpass", freq: 100 }, { type: "peaking" }, peak(100, 50)] }));
    expect(mixed.chain.bands).toHaveLength(1);
    expect(mixed.problems.map((p) => p.message)).toEqual([expect.stringMatching(/Band 2: the type “allpass”/), expect.stringMatching(/Band 3: the frequency is missing/), expect.stringMatching(/Band 4: gain 50 dB/)]);
  });
});

describe("labels", () => {
  it("formats frequencies and gains for people", () => {
    expect(formatFreq(32)).toBe("32 Hz");
    expect(formatFreq(1000)).toBe("1 kHz");
    expect(formatFreq(12_500)).toBe("12.5 kHz");
    expect(formatDb(3.46)).toBe("+3.5 dB");
    expect(formatDb(-2)).toBe("−2 dB");
    expect(formatDb(0.01)).toBe("0 dB");
  });
});
