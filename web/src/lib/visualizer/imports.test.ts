/** What this folder may use: the desktop app copies it as it is, displays and overlays load it without the app. */
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const root = path.join(process.cwd(), "src/lib/visualizer");
const files = readdirSync(root, { recursive: true, withFileTypes: true })
  .filter((entry) => entry.isFile())
  .map((entry) => path.relative(root, path.join(entry.parentPath, entry.name)).replaceAll("\\", "/"));
const isTest = (file: string) => /\.test\.ts$|(^|\/)testing\.ts$/.test(file);
const engine = files.filter((file) => !isTest(file));
// Each file is read and stripped once: the tests below go over all of them several times.
const texts = new Map<string, string>();
const codes = new Map<string, string>();
const once = (cache: Map<string, string>, file: string, make: () => string) => cache.get(file) ?? cache.set(file, make()).get(file)!;
const text = (file: string) => once(texts, file, () => readFileSync(path.join(root, file), "utf8"));
/** Without comments and the contents of template strings (GLSL). */
const code = (file: string) => once(codes, file, () => text(file).replace(/\/\*[\s\S]*?\*\/|(?<![:"'`])\/\/.*$/gm, ""));

interface Import {
  from: string;
  typeOnly: boolean;
  dynamic: boolean;
}
function importsOf(file: string): Import[] {
  const source = code(file);
  const found: Import[] = [];
  for (const [, clause = "", from] of source.matchAll(/^(?:import|export)\s+(?:([\w\s{},*]+?)\s+from\s+)?["']([^"']+)["']/gm))
    found.push({ from, dynamic: false, typeOnly: /^type\b/.test(clause) || (/^\{/.test(clause) && clause.replace(/[{}]/g, "").split(",").filter((n) => n.trim()).every((n) => /^\s*type\s/.test(n))) });
  for (const [, from] of source.matchAll(/\bimport\(\s*["']([^"']+)["']\s*\)/g)) found.push({ from, dynamic: true, typeOnly: false });
  return found;
}

// Reading some hundred files can take longer than the default 5 s on a busy machine.
describe("the engine's files", { timeout: 30_000 }, () => {
  it("are plain TypeScript", () => {
    expect(files.length).toBeGreaterThan(50);
    expect(files.filter((file) => !file.endsWith(".ts"))).toEqual([]);
  });

  it("import nothing from outside, except where the player's sound can be read", () => {
    const outside = engine.flatMap((file) =>
      importsOf(file)
        .filter(({ from }) => !from.startsWith("."))
        .map(({ from }) => `${file}: ${from}`),
    );
    expect(outside).toEqual(["analysis/sources/live.ts: @/lib/player/analysis-tap"]);
    const leaving = engine.flatMap((file) =>
      importsOf(file)
        .filter(({ from }) => from.startsWith(".") && path.posix.join(path.posix.dirname(file), from).startsWith(".."))
        .map(({ from }) => `${file}: ${from}`),
    );
    expect(leaving).toEqual([]);
  });

  it("never touch the player, the network, or run text as code", () => {
    const forbidden: [RegExp, string][] = [
      [/\beval\s*\(|new\s+Function\b|\bimportScripts\b/, "runs text"],
      [/\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon/, "network"],
      [/innerHTML|outerHTML|insertAdjacentHTML|document\.write/, "HTML from text"],
      [/\.(?:play|pause)\(\)|\.currentTime\s*=(?!=)|\.volume\s*=(?!=)|\.playbackRate\s*=(?!=)|\.muted\s*=(?!=)/, "plays, pauses or seeks"],
      [/createMediaElementSource|new\s+(?:webkit)?AudioContext/, "takes the sound"],
      [/\bconsole\./, "logs"],
      [/requestAnimationFrame|setInterval/, "a loop of its own"],
    ];
    const allowed = new Set(["render/ticker.ts: a loop of its own"]);
    const found = engine.flatMap((file) => forbidden.filter(([pattern]) => pattern.test(code(file))).map(([, what]) => `${file}: ${what}`));
    expect(found.filter((line) => !allowed.has(line))).toEqual([]);
  });

  it("keep what a layer or effect needs to draw out of the first download", () => {
    const heavy = engine
      .filter((file) => /^(layers|effects)\/[^/]+\/spec\.ts$|^(layers|effects|transitions|presets)\/index\.ts$/.test(file))
      .flatMap((file) =>
        importsOf(file)
          .filter(({ from, typeOnly, dynamic }) => !typeOnly && !dynamic && !/\/spec$|\/scene\/|^\.\/starter$/.test(from))
          .map(({ from }) => `${file}: ${from}`),
      );
    expect(heavy).toEqual([]);
  });

  it("don't reach from one layer into another", () => {
    const crossing = engine
      .filter((file) => /^(layers|effects)\/[^/]+\//.test(file))
      .flatMap((file) =>
        importsOf(file)
          .map(({ from }) => path.posix.join(path.posix.dirname(file), from))
          .filter((target) => /^(layers|effects|presets)\//.test(target) && target.split("/").slice(0, 2).join("/") !== file.split("/").slice(0, 2).join("/") && !target.startsWith("layers/shared/"))
          .map((target) => `${file}: ${target}`),
      );
    expect(crossing).toEqual([]);
  });
});
