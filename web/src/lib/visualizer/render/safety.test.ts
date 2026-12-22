import { describe, expect, it } from "vitest";
import { fakeCanvases, StageBench } from "./testing";
import { cellsOf, cleanSafety, DEFAULT_SAFETY, FLASH, FlashLimiter, GRID_H, GRID_W, PARTS, redSignal, seenByOthers, SUB_H, SUB_W, type FlashingChoice } from "./safety";

const CELLS = GRID_W * GRID_H;
const SUBS = SUB_W * SUB_H;
type Rgb = [number, number, number];
const gray = (v: number): Rgb => [v, v, v];
const light = (v: number) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);

/** Fills the limiter's parts with one color per cell. */
function paint(parts: Float32Array, color: (x: number, y: number) => Rgb): Float32Array {
  for (let y = 0; y < GRID_H; y += 1)
    for (let x = 0; x < GRID_W; x += 1) {
      const c = color(x, y);
      for (let j = y * PARTS; j < (y + 1) * PARTS; j += 1)
        for (let i = x * PARTS; i < (x + 1) * PARTS; i += 1) for (let p = 0; p < 3; p += 1) parts[p * SUBS + j * SUB_W + i] = c[p];
    }
  return parts;
}

/**
 * Runs a color over time through the limiter, on a part of the picture, and mixes as the picture would be mixed;
 * returns the luminance and the red signal shown in one cell there, and the mean luminance of the whole part. Colors
 * are linear, or screen values with `screen`.
 */
function look(color: (t: number) => Rgb, options: { seconds?: number; fps?: number; mode?: FlashingChoice; inside?: (x: number, y: number) => boolean; screen?: boolean } = {}) {
  const { seconds = 6, fps = 60, mode = "standard", inside = () => true, screen = false } = options;
  const limiter = new FlashLimiter(screen);
  const parts = new Float32Array(SUBS * 3);
  const cells = new Float32Array(CELLS * 3);
  const outs = new Float32Array(CELLS * 3);
  const shown: number[] = [];
  const red: number[] = [];
  const mean: number[] = [];
  let out = color(0);
  let probe = 0;
  for (let y = 0; y < GRID_H; y += 1) for (let x = 0; x < GRID_W; x += 1) if (inside(x, y)) probe = y * GRID_W + x;
  let kept = 0;
  for (let i = 0; i < seconds * fps; i += 1) {
    const c = color(i / fps);
    for (let y = 0; y < GRID_H; y += 1)
      for (let x = 0; x < GRID_W; x += 1) for (let p = 0; p < 3; p += 1) cells[p * CELLS + y * GRID_W + x] = inside(x, y) ? c[p] : 0.1;
    if (i === 0) outs.set(cells);
    limiter.step(paint(parts, (x, y) => (inside(x, y) ? c : gray(0.1))), 1 / fps, mode);
    let sum = 0;
    let count = 0;
    for (let c = 0; c < CELLS; c += 1) {
      const rgb = [0, 1, 2].map((p) => (outs[p * CELLS + c] = cells[p * CELLS + c] + (outs[p * CELLS + c] - cells[p * CELLS + c]) * limiter.keep[c]));
      if (!inside(c % GRID_W, Math.floor(c / GRID_W))) continue;
      const [r, g, b] = screen ? rgb.map(light) : rgb;
      sum += 0.2126 * r + 0.7152 * g + 0.0722 * b;
      count += 1;
    }
    mean.push(sum / count);
    const k = limiter.keep[probe];
    kept = Math.max(kept, k);
    out = [0, 1, 2].map((p) => c[p] + (out[p] - c[p]) * k) as Rgb;
    const [r, g, b] = screen ? out.map(light) : out;
    shown.push(0.2126 * r + 0.7152 * g + 0.0722 * b);
    red.push(redSignal(r, g, b));
  }
  return { shown, red, mean, kept };
}

/** A brightness over time, in gray. */
const run = (value: (t: number) => number, options: Parameters<typeof look>[1] = {}) => look((t) => gray(value(t)), options);

/** Pairs of opposite changes of at least 0.1 in the worst second (red: however light the darker side). */
function flashes(shown: number[], fps = 60, red = false): number {
  const at: number[] = [];
  let ref = shown[0];
  let direction = 0;
  shown.forEach((v, i) => {
    if (direction > 0 && v > ref) ref = v;
    else if (direction < 0 && v < ref) ref = v;
    else if (Math.abs(v - ref) >= 0.1 && (red || Math.min(v, ref) < 0.8)) {
      direction = v > ref ? 1 : -1;
      ref = v;
      at.push(i);
    }
  });
  let worst = 0;
  for (const start of at) worst = Math.max(worst, at.filter((i) => i >= start && i < start + fps).length);
  return worst / 2;
}

const blink = (hz: number, low = 0, high = 1) => (t: number) => ((t * hz) % 1 < 0.5 ? high : low);

/**
 * A gray picture given part by part (`value(t, x, y)`, x and y in parts), mixed as the picture would be: the most the
 * limiter kept, and the mean luminance shown, over the whole picture or `inside` (in parts).
 */
function pattern(value: (t: number, x: number, y: number) => number, options: { seconds?: number; inside?: (x: number, y: number) => boolean } = {}) {
  const { seconds = 4, inside = () => true } = options;
  const fps = 60;
  const limiter = new FlashLimiter();
  const parts = new Float32Array(SUBS * 3);
  const out = new Float32Array(SUBS);
  const mean: number[] = [];
  let kept = 0;
  for (let f = 0; f < seconds * fps; f += 1) {
    for (let y = 0; y < SUB_H; y += 1)
      for (let x = 0; x < SUB_W; x += 1) {
        const k = y * SUB_W + x;
        parts[k] = parts[SUBS + k] = parts[2 * SUBS + k] = value(f / fps, x, y);
      }
    limiter.step(parts, 1 / fps, "standard");
    let sum = 0;
    let n = 0;
    for (let y = 0; y < SUB_H; y += 1)
      for (let x = 0; x < SUB_W; x += 1) {
        const k = y * SUB_W + x;
        const keep = f === 0 ? 0 : limiter.keep[Math.floor(y / PARTS) * GRID_W + Math.floor(x / PARTS)];
        kept = Math.max(kept, keep);
        out[k] = parts[k] + (out[k] - parts[k]) * keep;
        if (!inside(x, y)) continue;
        sum += out[k];
        n += 1;
      }
    mean.push(sum / n);
  }
  return { kept, mean };
}
/** Lines `width` parts wide every `every` parts, `at` parts on. */
const line = (p: number, at: number, every: number, width: number) => (((p - at) % every) + every) % every < width;

// Each test runs the limiter's model over seconds of picture: about 2 s on its own, longer on a busy machine.
describe("flash limiter", { timeout: 30_000 }, () => {
  it.each([4, 6, 10, 15, 25])("holds a picture that flashes %i times a second under three", (hz) => {
    for (const fps of [30, 60, 144]) expect(flashes(run(blink(hz), { fps }).shown, fps)).toBeLessThanOrEqual(3);
    // After the first second nearly nothing is left of it.
    const late = run(blink(hz)).shown.slice(120);
    expect(Math.max(...late) - Math.min(...late)).toBeLessThan(0.15);
  });

  it("leaves a beat at 120 BPM, slow waves and small flicker alone", () => {
    expect(run(blink(2, 0.2, 0.9)).kept).toBe(0);
    expect(run((t) => 0.5 + 0.5 * Math.sin(t * 2)).kept).toBe(0);
    expect(run(blink(12, 0.4, 0.47)).kept).toBe(0);
    // Flicker between two very bright pictures isn't dangerous.
    expect(run(blink(12, 0.85, 1)).kept).toBe(0);
  });

  it("only cares about areas that are large enough", () => {
    expect(run(blink(10), { inside: (x, y) => x === 10 && y < 6 }).kept).toBe(0);
    // The same few cells in the middle and in a corner: the edge doesn't make them more.
    for (const [left, top] of [[14, 8], [0, 0], [GRID_W - 3, GRID_H - 4]]) expect(run(blink(10), { inside: (x, y) => x >= left && x < left + 3 && y >= top && y < top + 4 }).kept).toBe(0);
    const third = run(blink(10), { inside: (x, y) => x < 8 && y < 8 });
    expect(flashes(third.shown)).toBeLessThanOrEqual(3);
  });

  it("counts red apart: it is dangerous at less light", () => {
    const dim = look((t) => ((t * 8) % 1 < 0.5 ? [0.3, 0, 0] : [0, 0, 0]));
    expect(flashes(dim.red, 60, true)).toBeLessThanOrEqual(3);
    expect(flashes(look((t) => ((t * 8) % 1 < 0.5 ? [0.3, 0, 0] : [0, 0, 0]), { mode: "full" }).red, 60, true)).toBeGreaterThan(3);
    expect(redSignal(0.3, 0.3, 0.3)).toBe(0);
  });

  it("holds red against blue, where the red of a mix falls faster than the mix (below 0 it isn't red)", () => {
    for (const screen of [false, true])
      for (const hz of [3, 5, 10]) {
        const blink = (t: number): Rgb => ((t * hz) % 1 < 0.5 ? [1, 0, 0] : [0, 0, 1]);
        expect(flashes(look(blink, { screen }).red, 60, true)).toBeLessThanOrEqual(3);
        // Reduced: the red never moves by more than the rate allows, mixed in light or in screen values.
        const { red } = look(blink, { screen, mode: "reduced", seconds: 3 });
        for (let i = 1; i < red.length; i += 1) expect(Math.abs(red[i] - red[i - 1])).toBeLessThanOrEqual(0.5 / 60 + 1e-3);
      }
  });

  it("works out the mix in screen values for Canvas 2D: a darkening there is as slow as in light", () => {
    const { shown } = look((t) => gray(t < 0.5 ? 1 : 0), { screen: true, mode: "reduced", seconds: 4 });
    for (let i = 1; i < shown.length; i += 1) expect(Math.abs(shown[i] - shown[i - 1])).toBeLessThanOrEqual(0.5 / 60 + 1e-3);
    expect(shown.at(-1)).toBeLessThan(0.01);
  });

  it("holds the edge of a held area as firmly as its inside: the picture reads the cells smoothly scaled up", () => {
    const limiter = new FlashLimiter();
    const parts = new Float32Array(SUBS * 3);
    for (let i = 0; i < 114; i += 1) {
      const on = Math.floor(i / 6) % 2 === 0 ? 1 : 0;
      limiter.step(paint(parts, (x, y) => gray(x < 16 && y < 9 ? on : 0)), 1 / 60, "standard");
    }
    // White again, held. Between the last held cell (15) and the first that isn't (16), what is read is never less
    // than cell 15 needs.
    const at = (x: number, y: number) => y * GRID_W + x;
    expect(limiter.keep[at(15, 4)]).toBeGreaterThan(0.9);
    expect(limiter.wide[at(16, 4)]).toBeGreaterThanOrEqual(limiter.keep[at(15, 4)]);
    expect(limiter.wide[at(15, 9)]).toBeGreaterThanOrEqual(limiter.keep[at(15, 8)]);
    expect(limiter.wide[at(20, 4)]).toBe(0);
  });

  it("tells moving lines from flashes: thin or wide, slow or fast, lines that sweep through aren't held", () => {
    // Bright lines a part wide (thin lines at full HD), every 6 or 16 parts, sweeping down at 0.5 to 12 parts a frame:
    // as one part brightens another darkens, and a line crossing the edge of a neighborhood moves its mean by little.
    for (const [every, speed] of [[6, 0.5], [16, 2], [16, 12]]) expect(pattern((t, x, y) => (line(y, t * 60 * speed, every, 1) ? 0.9 : 0.02)).kept, `${every} ${speed}`).toBe(0);
    // A fine grid, as Horizon's, moving across and down.
    expect(pattern((t, x, y) => (line(x, t * 40, 5, 1) || line(y, t * 30, 6, 1) ? 1 : 0.02)).kept).toBe(0);
    // Bars two parts wide, half of the picture, moving sideways slowly enough that no part flashes three times a second.
    expect(pattern((t, x) => (line(x, t * 6, 4, 2) ? 0.9 : 0.02)).kept).toBe(0);
  });

  it("counts parts of it changing against each other once a change, however long it takes", () => {
    // Facets of a picture, half of them brightening while the others darken, over a quarter of a second, once a second
    // back and forth (as glass turning before a light): one flash a second, at 30 and 60 frames a second.
    const ease = (t: number) => 0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, Math.max(0, ((t % 1) - 0.1) / 0.25)));
    const swing = (t: number) => (Math.floor(t) % 2 === 0 ? ease(t) : 1 - ease(t));
    const facets = (t: number, x: number, y: number) => ((Math.floor(x / 8) + Math.floor(y / 8)) % 2 === 0 ? 0.25 + 0.3 * swing(t) : 0.55 - 0.3 * swing(t));
    expect(pattern(facets, { seconds: 5 }).kept).toBe(0);
  });

  it("holds patterns that flash together, however fine they are", () => {
    for (const [name, on] of [
      ["bars", (x: number) => line(x, 0, 4, 2)],
      ["stripes", (x: number) => x % 2 === 0],
      ["dots", (x: number, y: number) => x % 2 === 0 && y % 2 === 0],
    ] as const) {
      const { mean } = pattern((t, x, y) => (on(x, y) ? blink(10, 0.02, 0.9)(t) : 0.02));
      expect(flashes(mean), name).toBeLessThanOrEqual(3);
    }
    // Lines that sweep and flash together at the same time: caught all the same.
    expect(flashes(pattern((t, x, y) => (line(y, t * 30, 8, 3) ? blink(8, 0.02, 0.9)(t) : 0.02)).mean)).toBeLessThanOrEqual(3);
    // Half of it lighting up while the other half darkens: the mean stays, but it flashes.
    const checker = pattern((t, x, y) => ((Math.floor(x / 8) + Math.floor(y / 8)) % 2 === 0 ? blink(8)(t) : 1 - blink(8)(t)), { inside: (x, y) => x < 8 && y < 8 });
    expect(flashes(checker.mean)).toBeLessThanOrEqual(3);
  });

  it("lets go when the flashing stops", () => {
    const { shown } = run((t) => (t < 2 ? blink(10)(t) : 0.6), { seconds: 7 });
    expect(shown.at(-1)).toBeCloseTo(0.6, 2);
  });

  it("changes slowly at all times when flashing is reduced", () => {
    const { shown } = run((t) => (t < 0.5 ? 0 : 1), { mode: "reduced", seconds: 4.5 });
    for (let i = 1; i < shown.length; i += 1) expect(Math.abs(shown[i] - shown[i - 1])).toBeLessThanOrEqual(FLASH.calm / 60 + 1e-5);
    expect(shown.at(-1)).toBeCloseTo(1, 2);
  });

  it("lets nothing flash when flashing is reduced: a quarter of the picture at 2 to 15 Hz, its edge included", () => {
    const quarter = (x: number, y: number) => x < GRID_W / 2 && y < GRID_H / 2;
    for (const screen of [false, true])
      for (const hz of [2, 3, 5, 10, 15]) {
        const { mean } = run(blink(hz), { mode: "reduced", inside: quarter, screen });
        for (let i = 1; i < mean.length; i += 1) expect(Math.abs(mean[i] - mean[i - 1])).toBeLessThanOrEqual(FLASH.calm / 60 + 2e-3);
        expect(flashes(mean)).toBe(0);
      }
  });

  it("does nothing when the person allowed everything", () => {
    expect(run(blink(10), { mode: "full" }).kept).toBe(0);
  });

  it("reads pixels, as on black", () => {
    const pixels = new Uint8ClampedArray(SUBS * 4).fill(255);
    pixels.set([255, 0, 0, 255], 0);
    pixels.set([128, 128, 128, 128], 4);
    const parts = cellsOf(pixels, new Float32Array(SUBS * 3));
    expect([parts[0], parts[SUBS], parts[2 * SUBS]]).toEqual([1, 0, 0]);
    expect(parts[1]).toBeCloseTo(light(128 / 255) * (128 / 255));
    expect(parts[2]).toBe(1);
    expect(cellsOf(pixels, new Float32Array(SUBS * 3), true)[1]).toBeCloseTo((128 / 255) ** 2);
  });
});

it("keeps the limiter for what others see", () => {
  expect(seenByOthers({ ...DEFAULT_SAFETY, flashing: "full" }).flashing).toBe("standard");
  for (const flashing of ["standard", "reduced"] as const) expect(seenByOthers({ ...DEFAULT_SAFETY, flashing }).flashing).toBe(flashing);
});

it("settings from outside: anything unclear is the safe choice", () => {
  expect(cleanSafety(null)).toEqual(DEFAULT_SAFETY);
  expect(cleanSafety({ flashing: "yes", brightness: 0, contrast: NaN, intensity: 9, speed: "2" })).toEqual({ ...DEFAULT_SAFETY, brightness: 0.1 });
  expect(cleanSafety({ flashing: "full" }).flashing).toBe("full");
});

describe("the limiter on a stage", () => {
  const preset = { format: "sonara.visualizer.preset", version: 1, meta: { name: "P" }, scene: { layers: [{ id: "g", type: "gradient" }] } };
  /** Draws in one frame of a stage. */
  async function drawsWith(options: { shared?: boolean; transparent?: boolean; record?: boolean }, flashing: FlashingChoice = "full"): Promise<number> {
    const canvases = fakeCanvases();
    const live = { readyState: "live" };
    const original = HTMLCanvasElement.prototype.captureStream;
    HTMLCanvasElement.prototype.captureStream = function () {
      return { getVideoTracks: () => [live] } as unknown as MediaStream;
    };
    try {
      const bench = new StageBench({ backend: "webgl2", safety: { ...DEFAULT_SAFETY, flashing }, shared: options.shared, transparent: options.transparent });
      await bench.stage.show(preset);
      if (options.record) expect(bench.stage.stream()).not.toBeNull();
      bench.frames(5);
      const before = canvases.gl[0].draws;
      bench.frames(10);
      const draws = (canvases.gl[0].draws - before) / 10;
      // A recording that ended: the person's own choice counts again.
      if (options.record && flashing === "full") {
        live.readyState = "ended";
        const during = canvases.gl[0].draws;
        bench.frames(10);
        expect((canvases.gl[0].draws - during) / 10).toBeLessThan(draws);
      }
      bench.stage.dispose();
      return draws;
    } finally {
      HTMLCanvasElement.prototype.captureStream = original;
      canvases.restore();
    }
  }

  it("works for displays, overlays and recordings even when the person switched it off for their own screen", async () => {
    // On the person's own screen "full" saves the limiter's passes (measuring, counting, deciding, widening, a copy).
    expect(await drawsWith({})).toBeLessThanOrEqual((await drawsWith({}, "standard")) - 4);
    // What others see draws them all the same.
    for (const options of [{ shared: true }, { transparent: true }, { record: true }]) expect(await drawsWith(options), JSON.stringify(options)).toBe(await drawsWith(options, "standard"));
  });
});
