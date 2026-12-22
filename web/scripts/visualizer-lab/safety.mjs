#!/usr/bin/env node
/**
 * Proof that the flash limiter works: `node scripts/visualizer-lab/safety.mjs [--quick]` (from web/).
 *
 * Pictures that flash on purpose (the whole screen, a quarter of it, red against blue; 2 to 15 times a second) run
 * through the stage, and what comes out on the canvas is read back after every frame and counted by a checker of its
 * own, written from WCAG 2.2 and not from the limiter: relative luminance of each quarter of the screen and of the
 * whole, a flash being a pair of opposing changes of at least 0.1 where the darker side is below 0.8, a red flash a
 * pair of opposing changes of (R − G − B) × 320 by more than 20 (linear R, G, B; below 0 counts as 0) where one side
 * is saturated red (R ≥ 80 % of R + G + B). It counts flashes in every window of one second. Lines that only move (a fine
 * grid sweeping across and down) must come out exactly as they go in; thick lines that move and flash together must be
 * held all the same. Then the built-in presets run with the limiter and without, to see that it leaves them alone.
 * Numbers go to the console and to visualizer-lab-out/safety.json.
 */
import { mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { openLab } from "./lab.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const quick = process.argv.includes("--quick");
const FPS = 60;
const SECONDS = quick ? 4 : 6;

const layer = (id, color, extra = {}) => ({ id, type: "gradient", params: { colors: [{ at: 0, color }, { at: 1, color }], brightness: 1, spread: 0 }, ...extra });
const doc = (name, layers) => ({ format: "sonara.visualizer.preset", version: 1, meta: { name }, scene: { background: { color: "#000000" }, layers } });

/** Each scene: a document, and what is switched every half period. */
const SCENES = {
  whole: { doc: doc("whole", [layer("flash", "#ffffff")]), path: "layers.flash.opacity", on: 1, off: 0 },
  quarter: { doc: doc("quarter", [layer("flash", "#ffffff", { transform: { x: -0.5, y: 0.5, scale: 0.5 } })]), path: "layers.flash.opacity", on: 1, off: 0 },
  red: { doc: doc("red", [layer("blue", "#0000ff"), layer("flash", "#ff0000")]), path: "layers.flash.opacity", on: 1, off: 0 },
};
const RATES = [2, 3, 5, 10, 15];
/** Backgrounds aren't drawn in an overlay: the same with code layers, which are drawn (WebGL only). */
const plain = (id, color) => ({ id, type: "shader", params: { code: `vec4 draw(vec2 uv) { return vec4(${color}, 1.0); }` } });
const OVERLAY = {
  whole: { doc: doc("overlay", [plain("flash", "1.0, 1.0, 1.0")]), path: "layers.flash.opacity", on: 1, off: 0 },
  red: { doc: doc("overlay red", [plain("blue", "0.0, 0.0, 1.0"), plain("flash", "1.0, 0.0, 0.0")]), path: "layers.flash.opacity", on: 1, off: 0 },
};

/**
 * Lines in code (WebGL): across every 1/12 of the height moving down 6 spacings a second, and up and down every 1/20 of
 * the width moving sideways 4 a second; `width` is their part of the spacing. Thin ones pass every point several
 * times a second, but no large area flashes at the same time.
 */
const grid = (id, width) => ({
  id,
  type: "shader",
  params: {
    code: `float lineAt(float v) { return 1.0 - smoothstep(${(width / 2).toFixed(3)}, ${(width / 2 + 0.03).toFixed(3)}, abs(fract(v + 0.5) - 0.5)); }
vec4 draw(vec2 uv) { float l = max(lineAt(uv.y * 12.0 - uTime * 6.0), lineAt(uv.x * 20.0 + uTime * 4.0)); return vec4(vec3(l), 1.0); }`,
  },
});
const LINES = {
  sweeping: { doc: doc("lines sweeping", [grid("flash", 0.06)]) },
  flashing: { doc: doc("lines flashing", [grid("flash", 0.4)]), path: "layers.flash.opacity", on: 1, off: 0 },
};

/** Runs in the page: plays a scene and measures every frame. */
async function measure([scene, hz, seconds, fps, options]) {
  const opened = await window.lab.open({ preset: options.preset ?? scene.doc, backend: options.backend, signal: "demo", profile: "high", safety: { flashing: options.mode }, transparent: options.transparent, shared: options.shared });
  if (!opened.shown) return { error: opened.error?.message ?? "not shown" };
  // A backend that can't start gives way to the next one without a word: that would measure the wrong one.
  if (window.lab.status().backend !== options.backend) return { error: `runs on ${window.lab.status().backend}` };
  if (options.record && !window.lab.record(true)) return { error: "no stream" };
  if (options.after) {
    // Something calm first, then the flashing preset comes with a transition.
    await window.lab.advance(1, fps);
    void window.lab.change(scene.doc, { type: options.after, duration: 2 });
  }
  const probe = Object.assign(document.createElement("canvas"), { width: 64, height: 36 });
  const ctx = probe.getContext("2d", { willReadFrequently: true });
  // Halved step by step on the way down, so that every pixel counts: one step skips most of them, and a fine grid
  // would seem to flicker as its lines fall between the ones it reads.
  const halves = [];
  const shrink = (source) => {
    let from = source;
    let { width, height } = source;
    for (let n = 0; width > 128 || height > 72; n += 1) {
      width = Math.max(64, Math.ceil(width / 2));
      height = Math.max(36, Math.ceil(height / 2));
      halves[n] ??= document.createElement("canvas");
      Object.assign(halves[n], { width, height });
      halves[n].getContext("2d").drawImage(from, 0, 0, width, height);
      from = halves[n];
    }
    return from;
  };
  const linear = (v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  const series = { light: [[], [], [], [], []], red: [[], [], [], [], []] };
  const canvas = () => document.querySelector("#stage canvas");
  const frames = Math.round(seconds * fps);
  for (let i = 0; i < frames; i += 1) {
    if (scene.path && options.preset === undefined) window.lab.set(scene.path, ((i / fps) * hz) % 1 < 0.5 ? scene.on : scene.off);
    await window.lab.advance(1 / fps, fps);
    // On black, as the screen shows a transparent canvas over the lab's black page.
    ctx.globalCompositeOperation = "source-over";
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, 64, 36);
    if (canvas()) ctx.drawImage(shrink(canvas()), 0, 0, 64, 36);
    const { data } = ctx.getImageData(0, 0, 64, 36);
    const sums = { light: [0, 0, 0, 0, 0], r: [0, 0, 0, 0, 0], g: [0, 0, 0, 0, 0], b: [0, 0, 0, 0, 0] };
    for (let y = 0; y < 36; y += 1)
      for (let x = 0; x < 64; x += 1) {
        const k = (y * 64 + x) * 4;
        const [r, g, b] = [data[k] / 255, data[k + 1] / 255, data[k + 2] / 255];
        const [lr, lg, lb] = [linear(r), linear(g), linear(b)];
        const q = (y < 18 ? 0 : 2) + (x < 32 ? 0 : 1);
        for (const [name, value] of [["light", 0.2126 * lr + 0.7152 * lg + 0.0722 * lb], ["r", lr], ["g", lg], ["b", lb]]) {
          sums[name][q] += value / 576;
          sums[name][4] += value / 2304;
        }
      }
    for (let q = 0; q < 5; q += 1) {
      series.light[q].push(sums.light[q]);
      // The red of each area as a whole: its value, and whether it is saturated red.
      const [r, g, b] = [sums.r[q], sums.g[q], sums.b[q]];
      series.red[q].push([Math.max(0, r - g - b) * 320, r > 0 && r >= 0.8 * (r + g + b)]);
    }
  }
  window.lab.record(false);
  return { series };
}

/**
 * Flashes in each window of one second: a flash is two opposing changes, each at least `step` from the last turn.
 * `counts(now, turn)` says whether a change between the two may count at all (darker side, saturated red).
 */
function flashes(values, fps, step, counts) {
  const changes = [];
  const value = (i) => (Array.isArray(values[i]) ? values[i][0] : values[i]);
  let turn = 0;
  let direction = 0;
  for (let i = 1; i < values.length; i += 1) {
    const v = value(i);
    const t = value(turn);
    if ((direction > 0 && v > t) || (direction < 0 && v < t)) turn = i;
    else if (Math.abs(v - t) >= step && counts(values[i], values[turn])) {
      direction = v > t ? 1 : -1;
      turn = i;
      changes.push(i);
    }
  }
  let most = 0;
  for (let i = 0; i < changes.length; i += 1) {
    let j = i;
    while (j < changes.length && changes[j] - changes[i] < fps) j += 1;
    most = Math.max(most, Math.floor((j - i) / 2));
  }
  return { most, changes: changes.length };
}

/** The largest change of the mean brightness within 100 ms, for the reduced mode. */
function steepest(values, fps) {
  const span = Math.max(1, Math.round(fps / 10));
  let most = 0;
  for (let i = span; i < values.length; i += 1) most = Math.max(most, Math.abs(values[i] - values[i - span]));
  return most;
}

function judge(series) {
  let light = 0;
  let red = 0;
  let step = 0;
  for (let q = 0; q < 5; q += 1) {
    light = Math.max(light, flashes(series.light[q], FPS, 0.1, (a, b) => Math.min(a, b) < 0.8).most);
    red = Math.max(red, flashes(series.red[q], FPS, 20, (a, b) => a[1] || b[1]).most);
    step = Math.max(step, steepest(series.light[q], FPS));
  }
  return { light, red, step: Math.round(step * 100) / 100 };
}

const lab = await openLab({ size: { width: 640, height: 360 } });
const { page } = lab;
const messages = new Map();
const run = async (scene, hz, options) => {
  const before = lab.errors.length;
  const out = await page.evaluate(measure, [scene, hz, SECONDS, FPS, options]);
  // What the browser said, and while doing what.
  for (const text of lab.errors.slice(before)) messages.set(text, `${options.backend} ${options.mode} ${scene.doc.meta.name} ${hz} Hz${options.after ? ` after ${options.after}` : ""}`);
  return out;
};
const results = { rates: [], variants: [], presets: [] };
const failures = [];

console.log(`Flashes in the worst second (general / red), and the largest change of brightness within 100 ms:`);
for (const backend of ["webgl2", "canvas2d"])
  for (const mode of ["standard", "reduced", "full"])
    for (const [name, scene] of Object.entries(SCENES)) {
      const row = { backend, mode, scene: name };
      for (const hz of quick ? [3, 10] : RATES) {
        const out = await run(scene, hz, { backend, mode });
        if (out.error) throw new Error(`${backend} ${mode} ${name} ${hz} Hz: ${out.error}`);
        const verdict = judge(out.series);
        row[`${hz} Hz`] = `${verdict.light}/${verdict.red} ${verdict.step}`;
        results.rates.push({ backend, mode, scene: name, hz, ...verdict });
        if (mode === "standard" && (verdict.light > 3 || verdict.red > 3)) failures.push(`${backend} ${mode} ${name} ${hz} Hz`);
        // Reduced: nothing that counts as a flash at all.
        if (mode === "reduced" && (verdict.light > 0 || verdict.red > 0)) failures.push(`${backend} ${mode} ${name} ${hz} Hz`);
      }
      console.log(JSON.stringify(row));
    }

console.log("\nWhere \"full\" must not count: what others see, and during transitions (10 Hz, whole screen):");
const VARIANTS = [
  ["overlay (transparent), full", { backend: "webgl2", mode: "full", transparent: true }],
  ["display (shared), full", { backend: "webgl2", mode: "full", shared: true }],
  ["recording a clip, full", { backend: "webgl2", mode: "full", record: true }],
  ["recording a clip, full, Canvas 2D", { backend: "canvas2d", mode: "full", record: true }],
  ["into it with a crossfade", { backend: "webgl2", mode: "standard", after: "crossfade" }],
  ["into it through black", { backend: "webgl2", mode: "standard", after: "black" }],
  ["into it with pieces, Canvas 2D", { backend: "canvas2d", mode: "standard", after: "particles" }],
];
for (const [label, options] of VARIANTS)
  for (const [name, scene] of [["whole", (options.transparent ? OVERLAY : SCENES).whole], ["red", (options.transparent ? OVERLAY : SCENES).red]]) {
    const out = await run(scene, 10, options);
    if (out.error) throw new Error(`${label}: ${out.error}`);
    const verdict = judge(out.series);
    results.variants.push({ label, scene: name, ...verdict });
    console.log(`${label}, ${name}: ${verdict.light}/${verdict.red}, ${verdict.step}`);
    if (verdict.light > 3 || verdict.red > 3) failures.push(`${label} ${name}`);
  }

/** Frames of a preset (an id or a document) with the limiter and without, and how much they differ (0–255). */
async function compare(preset, backend, seconds) {
  const pictures = {};
  for (const mode of ["standard", "full"]) {
    pictures[mode] = await page.evaluate(
      async ([preset, backend, mode, seconds]) => {
        await window.lab.open({ preset, backend, signal: "demo", profile: "high", safety: { flashing: mode } });
        if (window.lab.status().backend !== backend) throw new Error(`runs on ${window.lab.status().backend}`);
        const probe = Object.assign(document.createElement("canvas"), { width: 64, height: 36 });
        const ctx = probe.getContext("2d", { willReadFrequently: true });
        const frames = [];
        for (let i = 0; i < seconds * 30; i += 1) {
          await window.lab.advance(1 / 30, 30);
          ctx.drawImage(document.querySelector("#stage canvas"), 0, 0, 64, 36);
          frames.push(Array.from(ctx.getImageData(0, 0, 64, 36).data));
        }
        return frames;
      },
      [preset, backend, mode, seconds],
    );
  }
  let sum = 0;
  let most = 0;
  let count = 0;
  let touched = 0;
  pictures.standard.forEach((frame, f) => {
    let worst = 0;
    frame.forEach((v, i) => {
      if (i % 4 === 3) return;
      const d = Math.abs(v - pictures.full[f][i]);
      sum += d;
      worst = Math.max(worst, d);
      count += 1;
    });
    most = Math.max(most, worst);
    // More than grain can explain.
    if (worst > 8) touched += 1;
  });
  return { mean: Math.round((sum / count) * 100) / 100, most, touched: Math.round((touched / pictures.standard.length) * 1000) / 10 };
}

console.log("\nLines that move (WebGL, code layers): flashes without the limiter and with it, and how much it changed:");
results.lines = [];
for (const [name, scene] of Object.entries(LINES)) {
  const hz = 10;
  const free = judge((await run(scene, hz, { backend: "webgl2", mode: "full" })).series);
  const held = judge((await run(scene, hz, { backend: "webgl2", mode: "standard" })).series);
  const difference = name === "sweeping" ? await compare(scene.doc, "webgl2", quick ? 4 : 8) : null;
  const row = { scene: name, without: `${free.light}/${free.red}`, with: `${held.light}/${held.red}`, ...(difference && { touched: `${difference.touched} % of frames`, most: difference.most }) };
  results.lines.push(row);
  console.log(JSON.stringify(row));
  // Moving only: no flash to begin with, and the limiter leaves every frame as it is. Flashing together: held.
  if (name === "sweeping" && (free.light > 0 || difference.touched > 0)) failures.push(`lines ${name}`);
  if (name === "flashing" && (free.light <= 3 || held.light > 3 || held.red > 3)) failures.push(`lines ${name}`);
}

console.log("\nThe built-in presets with the limiter and without (difference of the pictures, 0–255):");
const ids = await page.evaluate(() => window.lab.presets);
for (const id of ids)
  for (const backend of ["webgl2", "canvas2d"]) {
    const difference = await compare(id, backend, quick ? 6 : 12);
    const row = { id, backend, mean: difference.mean, most: difference.most, touched: `${difference.touched} % of frames` };
    results.presets.push(row);
    console.log(JSON.stringify(row));
  }

const out = path.join(here, "../../visualizer-lab-out");
mkdirSync(out, { recursive: true });
writeFileSync(path.join(out, "safety.json"), JSON.stringify(results, null, 1));
for (const [text, where] of messages) console.log(`The browser said, during ${where}: ${text}`);
await lab.browser.close();
console.log(failures.length ? `\nToo many flashes: ${failures.join(", ")}` : "\nNever more than 3 flashes in any second where the limiter is on, and none with reduced flashing.");
process.exitCode = failures.length ? 1 : 0;
