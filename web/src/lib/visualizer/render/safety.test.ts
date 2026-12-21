import { describe, expect, it } from "vitest";
import { cellsOf, cleanSafety, DEFAULT_SAFETY, FlashLimiter, GRID_H, GRID_W, redSignal, type FlashingChoice } from "./safety";

const CELLS = GRID_W * GRID_H;

/** Runs a brightness over time through the limiter, on a part of the picture; returns what is shown there. */
function run(value: (t: number) => number, options: { seconds?: number; fps?: number; mode?: FlashingChoice; inside?: (x: number, y: number) => boolean; red?: boolean } = {}) {
  const { seconds = 6, fps = 60, mode = "standard", inside = () => true, red = false } = options;
  const limiter = new FlashLimiter();
  const cells = new Float32Array(CELLS * 2);
  const shown: number[] = [];
  let out = value(0);
  let probe = 0;
  for (let y = 0; y < GRID_H; y += 1) for (let x = 0; x < GRID_W; x += 1) if (inside(x, y)) probe = y * GRID_W + x;
  let kept = 0;
  for (let i = 0; i < seconds * fps; i += 1) {
    const v = value(i / fps);
    for (let y = 0; y < GRID_H; y += 1) for (let x = 0; x < GRID_W; x += 1) cells[y * GRID_W + x + (red ? CELLS : 0)] = inside(x, y) ? v : 0.1;
    limiter.step(cells, 1 / fps, mode);
    const k = limiter.keep[probe];
    kept = Math.max(kept, k);
    out = v + (out - v) * k;
    shown.push(out);
  }
  return { shown, kept };
}

/** Pairs of opposite changes of at least 0.1 in the worst second. */
function flashes(shown: number[], fps = 60): number {
  const at: number[] = [];
  let ref = shown[0];
  let direction = 0;
  shown.forEach((v, i) => {
    if (direction > 0 && v > ref) ref = v;
    else if (direction < 0 && v < ref) ref = v;
    else if (Math.abs(v - ref) >= 0.1 && Math.min(v, ref) < 0.8) {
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

describe("flash limiter", () => {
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
    const signal = (on: boolean) => (on ? redSignal(0.3, 0, 0) : 0);
    expect(flashes(run((t) => signal((t * 8) % 1 < 0.5), { red: true }).shown)).toBeLessThanOrEqual(3);
    expect(redSignal(0.3, 0.3, 0.3)).toBe(0);
  });

  it("lets go when the flashing stops", () => {
    const { shown } = run((t) => (t < 2 ? blink(10)(t) : 0.6), { seconds: 7 });
    expect(shown.at(-1)).toBeCloseTo(0.6, 2);
  });

  it("changes slowly at all times when flashing is reduced", () => {
    const { shown } = run((t) => (t < 0.5 ? 0 : 1), { mode: "reduced", seconds: 4 });
    for (let i = 1; i < shown.length; i += 1) expect(Math.abs(shown[i] - shown[i - 1])).toBeLessThanOrEqual(0.5 / 60 + 1e-5);
    expect(shown.at(-1)).toBeCloseTo(1, 2);
  });

  it("does nothing when the person allowed everything", () => {
    expect(run(blink(10), { mode: "full" }).kept).toBe(0);
  });

  it("reads pixels", () => {
    const pixels = new Uint8ClampedArray(CELLS * 4).fill(255);
    pixels.set([255, 0, 0, 255], 0);
    const cells = cellsOf(pixels, new Float32Array(CELLS * 2));
    expect(cells[1]).toBeCloseTo(1);
    expect(cells[0]).toBeCloseTo(0.2126);
    expect(cells[CELLS]).toBeCloseTo(1.6);
    expect(cells[CELLS + 1]).toBe(0);
  });
});

it("settings from outside: anything unclear is the safe choice", () => {
  expect(cleanSafety(null)).toEqual(DEFAULT_SAFETY);
  expect(cleanSafety({ flashing: "yes", brightness: 0, contrast: NaN, intensity: 9, speed: "2" })).toEqual({ ...DEFAULT_SAFETY, brightness: 0.1 });
  expect(cleanSafety({ flashing: "full" }).flashing).toBe("full");
});
