#!/usr/bin/env node
/**
 * Pictures and numbers of the visualizer without the app: `node scripts/visualizer-lab/lab.mjs help` (from web/).
 *
 * Bundles page.ts with the Vite that vitest brings, opens it in Playwright's Chromium and moves its clock by hand, so
 * the same second of the same signal always gives the same picture. No server, no port, nothing from outside.
 */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { gzipSync } from "node:zlib";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.resolve(here, "../..");
const require = createRequire(path.join(web, "package.json"));
const ORIGIN = "http://localhost/lab";

const HELP = `node scripts/visualizer-lab/lab.mjs <what> [options]

  shot       Pictures at certain seconds: <out>/<preset>-<backend>-<second>.png
  sheet      Every preset at several seconds on one picture: <out>/sheet.png
  bench      Milliseconds, allocations, graphics card time, flashes, and what is left after closing
  previews   Writes the gallery's pictures, public/visualizer/<id>.webp (480×270)
  size       What the engine weighs, minified and gzipped

  --preset aurora,spectrum   built-in presets (default: all; "shot" needs one or --file)
  --file x.json              a preset from a file; --file and --preset may be mixed
  --backend webgl2           webgl2 | canvas2d | lite, several with commas (default webgl2)
  --signal demo              demo | silence | nothing (no analysis) | sweep | clicks | floor, waltz, ambient … (the
                             pieces of analysis/testing.ts) | <audio file> (default: the made-up song)
  --stored                   the signal as the server's analysis of a file: no waveform, one channel
  --at 2,5,9                 seconds into the signal
  --size 1280x720            CSS pixels
  --quality high             battery | minimal | low | balanced | high | ultra
  --cover sunset             sunset | light | dark | none
  --lyrics words             words | lines | plain | rtl | cjk | gaps | estimated | none
  --video                    the song has a video (a made-up one)
  --change 8                 the next song begins at this second; --next dark gives it that cover
  --palette artwork          artwork | theme | genre | time | procedural | playlist instead of the preset's colors
  --set path=value           changes a value after the start; may be given several times
  --flashing full            reduced | standard | full;  --motion reduced;  --intensity 0.5
  --transparent              no background (shown on a checkerboard)
  --out dir                  default: visualizer-lab-out (ignored by git)
  --where                    with bench: which functions allocate while it runs
  --software                 draws on the processor (SwiftShader) instead of the graphics card
`;

function parse(argv) {
  const [what = "help", ...rest] = argv;
  const options = { set: {} };
  for (let i = 0; i < rest.length; i += 1) {
    const [, name, joined] = /^--([a-z-]+)(?:=(.*))?$/s.exec(rest[i]) ?? [];
    if (!name) throw new Error(`What is "${rest[i]}"? Try "help".`);
    const flag = joined === undefined && (rest[i + 1] === undefined || rest[i + 1].startsWith("--"));
    const value = joined ?? (flag ? "true" : rest[(i += 1)]);
    if (name === "set") {
      const [, key, raw] = /^([^=]+)=(.*)$/s.exec(value) ?? [];
      if (!key) throw new Error("--set needs path=value");
      try {
        options.set[key] = JSON.parse(raw);
      } catch {
        options.set[key] = raw;
      }
    } else options[name] = value;
  }
  return { what, options };
}

/** Vite comes with vitest; a dependency of its own isn't needed. */
async function vite() {
  const entry = createRequire(require.resolve("vitest/package.json")).resolve("vite");
  return import(pathToFileURL(entry).href);
}

export async function bundle(entry, { minify = false, ssr = false } = {}) {
  const { build } = await vite();
  const result = await build({
    root: web,
    configFile: false,
    envFile: false,
    publicDir: false,
    logLevel: "error",
    resolve: { alias: { "@": path.join(web, "src") } },
    build: {
      write: false,
      minify,
      target: "esnext",
      modulePreload: false,
      reportCompressedSize: false,
      ssr: ssr ? entry : undefined,
      rollupOptions: { input: entry, preserveEntrySignatures: "strict", output: { format: "es", entryFileNames: "entry.js", chunkFileNames: "[name]-[hash].js" } },
    },
  });
  return (Array.isArray(result) ? result[0] : result).output;
}

const PAGE = `<!doctype html><meta charset="utf-8"><title>Lab</title>
<style>html,body{margin:0;background:#000}#stage{position:relative;overflow:hidden}.checks{background:repeating-conic-gradient(#666 0 25%,#999 0 50%) 0 0/24px 24px}</style>
<div id="stage"></div><script type="module" src="/lab/entry.js"></script>`;

export async function openLab({ software = false, size = { width: 1280, height: 720 }, signalFile = null, transparent = false } = {}) {
  const { chromium } = require("@playwright/test");
  const files = new Map((await bundle(path.join(here, "page.ts"))).map((file) => [file.fileName, file.type === "chunk" ? file.code : file.source]));
  const args = ["--force-color-profile=srgb"];
  if (software) args.push("--use-angle=swiftshader", "--enable-unsafe-swiftshader");
  else args.push(...(process.platform === "win32" ? ["--use-angle=d3d11"] : []), "--enable-gpu", "--ignore-gpu-blocklist");
  const browser = await chromium.launch({ args });
  const page = await browser.newPage({ viewport: size });
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error)));
  page.on("console", (message) => {
    // Reading a picture back makes the card wait; that is what the lab is for.
    if (["error", "warning"].includes(message.type()) && !message.text().includes("GPU stall due to ReadPixels")) errors.push(message.text());
  });
  await page.route("**/*", (route) => {
    const name = new URL(route.request().url()).pathname.replace(/^\/lab\/?/, "");
    if (name === "") return route.fulfill({ contentType: "text/html", body: PAGE });
    if (name === "signal" && signalFile) return route.fulfill({ contentType: "application/octet-stream", body: readFileSync(signalFile) });
    if (files.has(name)) return route.fulfill({ contentType: "text/javascript", body: files.get(name) });
    return route.fulfill({ status: 404, body: "" });
  });
  await page.goto(ORIGIN);
  await page.waitForSelector("html[data-ready]", { state: "attached" });
  await page.evaluate(([w, h, checks]) => {
    const box = document.getElementById("stage");
    box.style.width = `${w}px`;
    box.style.height = `${h}px`;
    if (checks) box.className = "checks";
  }, [size.width, size.height, transparent]);
  return { browser, page, errors };
}

/** Goes there; on the way, at `change.at`, the next song begins. */
async function moveTo(page, from, to, change = null) {
  if (change && change.at >= from && change.at < to) {
    await move(page, from, change.at);
    await page.evaluate((cover) => window.lab.song(cover), change.cover);
    return move(page, change.at, to);
  }
  return move(page, from, to);
}

/** To a second of the signal: quickly, and the last stretch at 60 frames per second. */
async function move(page, from, to) {
  const slow = Math.min(2.5, to - from);
  if (to - from > slow) await page.evaluate((s) => window.lab.advance(s, 30), to - from - slow);
  if (slow > 0) await page.evaluate((s) => window.lab.advance(s, 60), slow);
}

/** Everything V8 hands out while `frames` frames are drawn, and by whom. */
async function allocations(page, frames) {
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("HeapProfiler.enable");
  await cdp.send("HeapProfiler.startSampling", { samplingInterval: 256, includeObjectsCollectedByMajorGC: true, includeObjectsCollectedByMinorGC: true });
  await page.evaluate((n) => window.lab.advance(n / 60, 60), frames);
  const { profile } = await cdp.send("HeapProfiler.stopSampling");
  await cdp.detach();
  const by = new Map();
  let total = 0;
  const walk = (node, ours) => {
    const { functionName, url, lineNumber } = node.callFrame;
    const here = url.includes("/lab/") ? `${functionName || "(anonymous)"} ${url.split("/").pop()}:${lineNumber + 1}` : ours;
    total += node.selfSize;
    if (node.selfSize) by.set(here, (by.get(here) ?? 0) + node.selfSize);
    for (const child of node.children) walk(child, here);
  };
  walk(profile.head, "(outside)");
  const where = [...by].sort((a, b) => b[1] - a[1]).slice(0, 12).map(([name, size]) => `${Math.round(size / frames)} ${name}`);
  return { perFrame: Math.round(total / frames), where };
}

function listed(value, fallback) {
  return value ? value.split(",").filter(Boolean) : fallback;
}

async function main() {
  const { what, options } = parse(process.argv.slice(2));
  if (what === "help") return console.log(HELP);
  if (what === "size") return size();
  if (!["shot", "sheet", "bench", "previews"].includes(what)) throw new Error(`"${what}"? Try "help".`);
  if (options.cover && !["sunset", "light", "dark", "none"].includes(options.cover)) throw new Error(`There is no cover "${options.cover}": sunset, light, dark or none.`);

  const [width, height] = (options.size ?? (what === "sheet" || what === "previews" ? "960x540" : "1280x720")).split("x").map(Number);
  const signal = options.signal ?? "demo";
  const signalFile = existsSync(signal) ? path.resolve(signal) : null;
  const transparent = options.transparent === "true";
  const lab = await openLab({ software: options.software === "true", size: { width, height }, signalFile, transparent });
  const { page, errors } = lab;
  const out = path.resolve(options.out ?? "visualizer-lab-out");
  const { presets: all, signals } = await page.evaluate(() => ({ presets: window.lab.presets, signals: window.lab.signals }));
  if (!signalFile && !signals.includes(signal)) {
    await lab.browser.close();
    throw new Error(`There is no file "${signal}". Signals: ${signals.join(", ")}`);
  }
  const presets = listed(options.preset === "all" ? undefined : options.preset, options.file ? [] : all).map((id) => ({ name: id, preset: id }));
  for (const file of listed(options.file, [])) presets.push({ name: path.basename(file, ".json"), preset: JSON.parse(readFileSync(file, "utf8")) });
  const backends = listed(options.backend, ["webgl2"]);
  const base = {
    signal: signalFile ? "/lab/signal" : signal,
    stored: options.stored === "true",
    profile: options.quality ?? "high",
    transparent,
    cover: options.cover,
    lyrics: options.lyrics,
    video: options.video === "true",
    palette: options.palette,
    set: options.set,
    safety: { ...(options.flashing && { flashing: options.flashing }), ...(options.motion && { motion: options.motion }), ...(options.intensity && { intensity: Number(options.intensity) }) },
  };
  const change = options.change ? { at: Number(options.change), cover: options.next ?? "dark" } : null;
  let bad = false;

  const open = async (preset, backend, extra = {}) => {
    const result = await page.evaluate((o) => window.lab.open(o), { ...base, preset: preset.preset, backend, ...extra });
    if (!result.shown || result.problems.length || result.notes.length || result.backend !== backend) {
      bad ||= !result.shown;
      console.log(`${preset.name} (${backend}, drawn with ${result.backend}):`, JSON.stringify({ shown: result.shown, error: result.error, problems: result.problems, notes: result.notes }, null, 1));
    }
    return result;
  };

  try {
    if (what === "shot") {
      mkdirSync(out, { recursive: true });
      const at = listed(options.at, ["2", "5", "9"]).map(Number).sort((a, b) => a - b);
      for (const preset of presets)
        for (const backend of backends) {
          await open(preset, backend);
          let time = 0;
          for (const second of at) {
            await moveTo(page, time, second, change);
            time = second;
            const file = path.join(out, `${preset.name}-${backend}-${second}.png`);
            await page.screenshot({ path: file, clip: { x: 0, y: 0, width, height } });
            console.log(file);
          }
        }
    } else if (what === "sheet") {
      mkdirSync(out, { recursive: true });
      const at = listed(options.at, ["3", "9", "26", "33"]).map(Number).sort((a, b) => a - b);
      const rows = [];
      for (const preset of presets)
        for (const backend of backends) {
          await open(preset, backend);
          let time = 0;
          const pictures = [];
          for (const second of at) {
            await moveTo(page, time, second, change);
            time = second;
            pictures.push((await page.screenshot({ type: "jpeg", quality: 90, clip: { x: 0, y: 0, width, height } })).toString("base64"));
          }
          rows.push({ name: `${preset.name} · ${backend}`, pictures });
        }
      const w = 480;
      const h = Math.round((w * height) / width);
      const sheet = await lab.browser.newPage({ viewport: { width: Math.min(4, at.length) * (w + 8) + 8, height: 200 } });
      await sheet.setContent(`<style>body{margin:8px;background:#222;color:#ddd;font:13px system-ui}div{display:flex;flex-wrap:wrap;gap:8px;margin:2px 0 10px}img{width:${w}px;height:${h}px}</style>${rows.map((row) => `${row.name}, at ${at.join(", ")} s<div>${row.pictures.map((p) => `<img src="data:image/jpeg;base64,${p}">`).join("")}</div>`).join("")}`);
      const file = path.join(out, "sheet.png");
      await sheet.screenshot({ path: file, fullPage: true });
      await sheet.close();
      console.log(file);
    } else if (what === "previews") {
      const folder = options.out ? out : path.join(web, "public/visualizer");
      mkdirSync(folder, { recursive: true });
      const { PREVIEW_AT } = await import("./preview-times.mjs");
      for (const preset of presets) {
        await open(preset, "webgl2");
        const second = options.at ? Number(options.at) : (PREVIEW_AT[preset.name] ?? 30);
        await moveTo(page, 0, second);
        const address = await page.evaluate(() => window.lab.frameAsWebp(480, 270, 0.86));
        const file = path.join(folder, `${preset.name}.webp`);
        const bytes = Buffer.from(address.split(",")[1], "base64");
        writeFileSync(file, bytes);
        console.log(file, `${(bytes.length / 1024).toFixed(1)} KB`);
      }
    } else {
      const rows = {};
      for (const preset of presets)
        for (const backend of backends) {
          const started = await open(preset, backend);
          await page.evaluate(() => window.lab.advance(3, 60));
          const cost = await page.evaluate(() => window.lab.cost(300, 60));
          const allocated = await allocations(page, 300);
          await open(preset, backend, { live: true, from: 28 });
          const stats = await page.evaluate((s) => window.lab.run(s), Number(options.seconds ?? 4));
          await open(preset, backend, { safety: { ...base.safety, flashing: "full" }, from: 27 });
          const flashes = await page.evaluate(() => window.lab.flashes(12));
          const closed = await page.evaluate(() => window.lab.close());
          rows[`${preset.name} ${backend}`] = {
            "start ms": started.startMs,
            fps: Math.round(stats.fps),
            "frame ms": Number(cost.msPerFrame.toFixed(2)),
            "worst ms": Number(cost.worstMs.toFixed(1)),
            "GPU ms": stats.gpuMs === null ? "?" : Number(stats.gpuMs.toFixed(2)),
            "bytes/frame": allocated.perFrame,
            "GL objects": closed.live,
            left: `${closed.left} / ${closed.after}`,
            "limiter on": `${Math.round(flashes.hot * 100)} %`,
          };
          if (options.where === "true") console.log(`${preset.name} ${backend} allocates in`, allocated.where, `worst frame at ${cost.worstAt.toFixed(2)} s`);
          if (closed.left || flashes.hot > 0) bad = true;
        }
      console.table(rows);
      console.log(`${width}×${height}, ${base.profile}. "left": what the engine and the browser still count after closing. "limiter on": how much of the time the preset would flash; must be 0 %.`);
    }
  } finally {
    await lab.browser.close();
  }
  if (errors.length) {
    bad = true;
    console.log(`From the page:\n${[...new Set(errors)].slice(0, 20).join("\n")}`);
  }
  if (bad) process.exitCode = 1;
}

async function size() {
  const output = await bundle(path.join(web, "src/lib/visualizer/index.ts"), { minify: "oxc" });
  const chunks = output.filter((file) => file.type === "chunk");
  const byName = new Map(chunks.map((chunk) => [chunk.fileName, chunk]));
  const core = new Set();
  const add = (name) => {
    if (core.has(name) || !byName.has(name)) return;
    core.add(name);
    byName.get(name).imports.forEach(add);
  };
  add("entry.js");
  const kb = (list) => (list.reduce((sum, chunk) => sum + gzipSync(chunk.code).length, 0) / 1024).toFixed(1);
  console.log(`Core: ${kb([...core].map((name) => byName.get(name)))} KB gzip in ${core.size} file(s), of 70 allowed`);
  for (const chunk of chunks.filter((c) => !core.has(c.fileName))) console.log(`${kb([chunk]).padStart(8)} KB  ${chunk.fileName}  ${(chunk.facadeModuleId ?? "").replace(/\\/g, "/").split("/visualizer/")[1] ?? ""}`);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url))
  main().catch((error) => {
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = 1;
  });
