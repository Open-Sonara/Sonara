import { describe, expect, it } from "vitest";
import { CONVERTED } from "../__fixtures__/converted";
import { MILK } from "../__fixtures__/milk";
import { parseEquations } from "./eel";
import { compactMilk, MAX_FILE_BYTES, readMilk } from "./file";
import { parseScript } from "./js";
import { compactConverted, readConverted } from "./json";
import type { MilkPreset } from "./preset";
import { FRAME_BUDGET, Machine, MemoryBuffer, Pool } from "./program";
import { readPreset } from "./read";
import { MilkError, type Node } from "./tree";

const milk = (text: string): MilkPreset => {
  const read = readMilk(text);
  if (!read.preset) throw new Error(read.error);
  return read.preset;
};
const converted = (text: string): MilkPreset => {
  const read = readConverted(text);
  if (!read.preset) throw new Error(read.error);
  return read.preset;
};

/** Runs equations `frames` times, as one block of a preset, and gives the variables. */
function run(tree: Node, frames = 1, seed = 0.5) {
  const machine = new Machine(seed);
  const pool = new Pool(machine);
  const block = pool.add(tree);
  pool.ready();
  for (let i = 0; i < frames; i += 1) {
    machine.left = FRAME_BUDGET;
    block.run();
  }
  return { get: (name: string) => pool.slots[pool.slot(name)], machine };
}
const eel = (text: string, frames = 1, seed = 0.5) => run(parseEquations(text), frames, seed);
const js = (text: string) => run(parseScript(text));

describe("reading .milk files", () => {
  it("takes keys in any case, CRLF, comments, and a version 1 file", () => {
    const preset = milk(MILK.basicWave);
    expect(preset).toMatchObject({ format: "milk", version: 100, warp: "", comp: "", language: "hlsl" });
    expect(preset.values).toMatchObject({ gamma: 1.5, decay: 0.95, wave_mode: 2, wave_additive: 1, wave_thick: 1, wave_brighten: 1, wave_mystery: 0.1, zoom: 1.02, rot: 0.01 });
    expect(preset.frame.text).toContain("wave_g = 0.5");
    expect(preset.frame.text).not.toContain("at the end");
    expect(preset.frame.lines.map((l) => l.line)).toEqual([1, 2, 3]);
  });

  it("copes with files written by hand: no section, spaces, a mark in front, keys twice, gaps in the numbers", () => {
    const preset = milk(MILK.gaps);
    // The first of two keys counts, as in MilkDrop.
    expect(preset.values).toMatchObject({ zoom: 1.05, decay: 0.9 });
    // Code ends at the first number that is missing; a list may start at 0.
    expect(preset.frame.text).toBe("a = 1;b = 2;");
    expect(preset.pixel.text).toBe("d = 4;");
  });

  it("uses defaults for what is missing and keeps numbers in their range", () => {
    const preset = milk("[preset00]\nfDecay=5\nnWaveMode=99.7\nfWaveSmoothing=2\nzoom=abc\nob_size=-1\nwave_x=0.25junk\n");
    expect(preset.values).toMatchObject({ decay: 1, wave_mode: 15, wave_smoothing: 0.9, zoom: 1, ob_size: 0, wave_x: 0.25, gamma: 2, warp: 1, echo_zoom: 2, mv_a: 0 });
    expect(preset.waves).toEqual([]);
    expect(preset.shapes).toEqual([]);
  });

  it("joins shader lines without their backticks, only when the file says it has shaders", () => {
    const preset = milk(MILK.warpShader);
    expect(preset.version).toBe(201);
    expect(preset.warp.split("\n")[0]).toBe("shader_body");
    expect(preset.warp).toContain("float2 d = texsize.zw * 2;");
    expect(preset.warp).not.toContain("`");
    expect(milk(MILK.warpShader.replace("PSVERSION_WARP=2", "PSVERSION_WARP=0")).warp).toBe("");
    // Before version 2 there were no shaders.
    expect(milk(MILK.warpShader.replace("MILKDROP_PRESET_VERSION=201", "MILKDROP_PRESET_VERSION=100")).warp).toBe("");
  });

  it("reads waves and shapes that are switched on, with their own equations", () => {
    const preset = milk(MILK.customWaves);
    expect(preset.waves.map((w) => w.index)).toEqual([0, 1]);
    expect(preset.waves[0].values).toMatchObject({ samples: 256, spectrum: 1, thick: 1, additive: 1, scaling: 1.5, r: 1, g: 0.5 });
    expect(preset.waves[0].init.text).toBe("t1 = 0.25;");
    expect(preset.waves[1].values).toMatchObject({ usedots: 1, sep: 20 });
    const shapes = milk(MILK.shapes).shapes;
    expect(shapes[0].values).toMatchObject({ sides: 6, num_inst: 5, additive: 1, thick: 1, border_a: 0.6 });
    expect(shapes[1].values).toMatchObject({ textured: 1, sides: 40, tex_zoom: 1.4 });
    expect(milk(MILK.version1).values).toMatchObject({ mv_a: 1, mv_x: 8, warp_speed: 2, warp_scale: 0.5, wrap: 0 });
    expect(milk(MILK.version1).pixel.text).toContain("rad*0.02");
  });

  it("says no to anything else, and to files that are too large", () => {
    expect(readMilk("hello\nworld")).toEqual({ error: "This isn’t a MilkDrop preset." });
    expect(readMilk("zoom=1\n" + " ".repeat(MAX_FILE_BYTES))).toHaveProperty("error");
    expect(readPreset(CONVERTED.eel).preset?.format).toBe("json");
    expect(readPreset(MILK.mesh).preset?.format).toBe("milk");
  });

  it("makes long files shorter without changing what they do", () => {
    const padded = MILK.compShader.replace(/\n/g, "   // a remark that takes room\n") + "fRating=3\nzoom=1.0\n";
    const short = compactMilk(padded);
    expect(short).not.toContain("remark");
    expect(short.length).toBeLessThan(padded.length - 500);
    const [a, b] = [milk(padded), milk(short)];
    expect(b.values).toEqual(a.values);
    const plain = (shader: string) => shader.replace(/\/\/[^\n]*/g, "").replace(/\s+/g, " ").trim();
    expect(plain(b.comp)).toBe(plain(a.comp));
    const loops = milk(compactMilk(MILK.loops));
    expect(loops.frame.text.replace(/\s/g, "")).toBe(milk(MILK.loops).frame.text.replace(/\s/g, ""));
  });
});

describe("reading converted presets", () => {
  it("takes MilkDrop's own equations when the file has them", () => {
    const preset = converted(CONVERTED.eel);
    expect(preset).toMatchObject({ format: "json", language: "glsl" });
    expect(preset.frame).toMatchObject({ dialect: "eel" });
    expect(preset.frame.text).toContain("zoom = 1 + 0.02*sin(time*q1)");
    expect(preset.init.text).not.toContain("comment");
    expect(preset.values).toMatchObject({ decay: 0.94, gamma: 1.4, wave_mode: 3, wave_additive: 1, mv_a: 0 });
  });

  it("else the JavaScript, and shows motion vectors unless the file says no", () => {
    const preset = converted(CONVERTED.script);
    expect(preset.frame.dialect).toBe("js");
    expect(preset.values.mv_a).toBe(1);
    const parts = converted(CONVERTED.parts);
    expect(parts.shapes.map((s) => s.index)).toEqual([0]);
    expect(parts.waves[0].point.text).toContain("a.value1");
    expect(converted(compactConverted(CONVERTED.parts))).toEqual(parts);
  });

  it("says no to JSON that isn't a preset", () => {
    expect(readConverted("{}")).toHaveProperty("error");
    expect(readConverted("{ broken")).toHaveProperty("error");
    expect(readConverted('{"baseVals": []}')).toHaveProperty("error");
  });
});

describe("equations", () => {
  it("calculate as MilkDrop's guide says (worked out by hand)", () => {
    const { get } = eel(milk(MILK.functions).frame.text);
    const expected: Record<string, number> = {
      a1: 0.5, a2: 0, a3: 1, a4: 1, a5: 1, a6: 15, a7: 2, a8: 1, a9: 1,
      b1: 9, b2: 4, b3: 0.5, b4: 1024, b5: -1, b6: 2, b7: -2, b8: 0, b9: 4,
      c1: 10, c2: Math.PI / 4, c3: 3, c4: 1, c5: 0, c6: 0, c7: 0, c8: 0, c9: 1,
      d1: 7, d2: 3,
    };
    for (const [name, value] of Object.entries(expected)) expect([name, get(name)]).toEqual([name, expect.closeTo(value, 9)]);
    for (const name of ["r1", "r2"]) {
      expect(Number.isInteger(get(name))).toBe(true);
      expect(get(name)).toBeGreaterThanOrEqual(0);
      expect(get(name)).toBeLessThan(10);
    }
  });

  it("run loops, while, both buffers, memset, memcpy and registers", () => {
    const preset = milk(MILK.loops);
    const machine = new Machine(0.5);
    const pool = new Pool(machine);
    const init = pool.add(parseEquations(preset.init.text));
    const frame = pool.add(parseEquations(preset.frame.text));
    pool.ready();
    init.run();
    frame.run();
    const q = (n: number) => pool.slots[pool.slot(`q${n}`)];
    // 0² + 1² + … + 9² = 285
    expect([q(1), q(2), q(3), q(4), q(5)]).toEqual([285, 50, 11, 10, 12]);
  });

  it("read from left to right, also when the right side writes what the left one read", () => {
    const { get } = eel("x = 1; y = x + (x = 5); z = 2; z += (z = 3); megabuf(1) = 7; i = 1; w = megabuf(i) + (i = 2); reg01 = 4; r = reg01 * (reg01 = 2); v = (x > 2 ? a : b) = 3;");
    expect([get("y"), get("z"), get("w"), get("r"), get("a"), get("b"), get("v")]).toEqual([6, 5, 9, 8, 3, 0, 3]);
  });

  it("keep variables from frame to frame, give the same chance for the same seed", () => {
    expect(eel("n = n + 1;", 5).get("n")).toBe(5);
    const roll = (seed: number) => [1, 2, 3].map(() => eel("r = rand(1000);", 1, seed).get("r"));
    expect(roll(0.25)).toEqual(roll(0.25));
    expect(eel("r = rand(1000);", 1, 0.25).get("r")).not.toBe(eel("r = rand(1000);", 1, 0.75).get("r"));
  });

  it("can't stop the page or leave numbers that aren't ones", () => {
    const preset = milk(MILK.hostile);
    const started = performance.now();
    const { get, machine } = eel(preset.frame.text, 3);
    expect(performance.now() - started).toBeLessThan(2000);
    expect(machine.left).toBeLessThanOrEqual(0);
    expect(get("q1")).toBe(0);
    expect(Number.isFinite(get("x"))).toBe(true);
    const { get: after } = eel("big = 10^300 * 10^300; nan = 0/0 + log(-1) + acos(5); q1 = big + nan; megabuf(1e12) = 5; megabuf(-1) = 5; q2 = megabuf(1e12) + megabuf(-1);");
    expect([after("big"), after("nan"), after("q1"), after("q2")]).toEqual([0, 0, 0, 0]);
  });

  it("refuse what is too deep, and read what is merely long", () => {
    expect(() => parseEquations(`x = ${"(".repeat(5000)}1${")".repeat(5000)};`)).toThrow(MilkError);
    expect(eel(`x = ${Array.from({ length: 1000 }, () => "1").join(" + ")};`).get("x")).toBe(1000);
    expect(() => parseEquations(`x = ${Array.from({ length: 50_000 }, () => "1").join(" + ")};`)).toThrow(MilkError);
    expect(() => parseEquations("x = (1 + ;")).toThrow(MilkError);
    expect(() => parseEquations("x = nofunction(1);")).toThrow(MilkError);
  });

  it("let buffers take only the memory they use, up to a limit", () => {
    const machine = new Machine(0.5);
    const buffer = new MemoryBuffer(machine);
    buffer.set(5, 2);
    buffer.set(2.99999999, 3);
    expect([buffer.get(5), buffer.get(3), buffer.get(4), machine.pages]).toEqual([2, 3, 0, 1]);
    for (let i = 0; i < 600; i += 1) buffer.set(i * 8192, 1);
    expect(machine.pages).toBe(512);
    expect(buffer.get(599 * 8192)).toBe(0);
  });
});

describe("the converted packs' JavaScript", () => {
  it("is read, never run, and means what MilkDrop's equations mean", () => {
    const { get } = js("a.x=div(1,0);a.y=above(2,1)?3:4;a.z=Math.pow(2,3)+sqr(2);a.w=.00001<Math.abs(bnot(0))?mod(7,3):-1;a.v=Math.floor(-2.5)+Math.max(1,2);");
    expect([get("x"), get("y"), get("z"), get("w"), get("v")]).toEqual([0, 3, 12, 1, -1]);
    const loop = js("for(var i=a.k=0;8>i;i++)a.gmegabuf[Math.floor(a.k)]=a.k*2,a.k+=1;a.q3=a.gmegabuf[Math.floor(3)];");
    expect([loop.get("k"), loop.get("q3")]).toEqual([8, 6]);
    expect(js(converted(CONVERTED.script).frame.text).get("q3")).toBe(6);
  });

  it("refuses everything outside its few forms", () => {
    for (const text of ["a.f=function(){return 1};", "window.alert(1);", "a.x=eval('1');", "a.names=['left'];", "a.x=this.y;", "a.x=new Date();", 'a.s="text";', "a.x=1;/* never ends", "a.x=1;/*/"])
      expect(() => parseScript(text), text).toThrow(MilkError);
    expect(js("/**/a.x=/* one */2;/* two\n */").get("x")).toBe(2);
  });

  it("takes as long for comments that never end as for any text of its size", () => {
    const text = "/*".repeat(128 * 1024); // 256 KB
    const began = performance.now();
    expect(() => parseScript(text)).toThrow(MilkError);
    expect(performance.now() - began).toBeLessThan(500);
  });
});
