import { describe, expect, it } from "vitest";
import { checkShader } from "../../scene/shader-check";
import { checkForeign, liftGlobals } from "./common";
import { fromSlot, readDeclared, Slots, startValues, toSlot, type DeclaredParam } from "./declare";
import type { IsfPlan } from "./isf";
import { planShader } from "./plan";
import { scaleFor } from "./probe";
import { setChannel } from "./shadertoy";
import { SOUND_WIDTH, toyNoise, ToyLevels, toyWave } from "./sound";
import { STARTER } from "./starter";
import { PARAMS } from "./spec";
import { createFrame, dbToSpectrum } from "../../analysis/frame";

const DRAW = "vec4 draw(vec2 uv) { return vec4(uv, 0.0, 1.0); }";
const declared = (text: string) => {
  const slots = new Slots();
  readDeclared(text, slots);
  return slots;
};
const issues = (code: string) => planShader(code).issues.map((i) => `${i.line}: ${i.message}`);

describe("values that code declares", () => {
  it("reads names, ranges and starts", () => {
    const { params, problems } = declared(`
uniform float twist; // "Twist of the arms" 0..4 = 1.5
uniform int arms; // 2..9 = 5
uniform highp float uSoftEdge;
uniform bool mirrored; // = true
uniform int shape; // "Shape" Round | Square | Star = 1
uniform vec2 center; // -1..1 = 0.5, -0.5
uniform vec3 tint; // = palette:3
uniform vec4 glow; // "Glow" = #f80
uniform sampler2D ramp_colors; // gradient "Ramp" = palette:0 #ff8800
uniform sampler2D photo; // = cover
/* uniform float gone; */
// uniform float gone_too;
`);
    expect(problems).toEqual([]);
    expect(params.map((p) => [p.name, p.label, p.type, p.slots.join(), p.line])).toEqual([
      ["twist", "Twist of the arms", "float", "p1", 2],
      ["arms", "Arms", "int", "p2", 3],
      ["uSoftEdge", "Soft edge", "float", "p3", 4],
      ["mirrored", "Mirrored", "bool", "p4", 5],
      ["shape", "Shape", "choice", "p5", 6],
      ["center", "Center", "vec2", "p6,p7", 7],
      ["tint", "Tint", "color", "color_a", 8],
      ["glow", "Glow", "color", "color_b", 9],
      ["ramp_colors", "Ramp colors", "gradient", "colors", 10],
      ["photo", "Photo", "image", "image", 11],
    ]);
    expect(startValues(params)).toEqual({
      p1: 0.375,
      p2: 0.428571,
      p3: 0.5,
      p4: 1,
      p5: 0.5,
      p6: 0.75,
      p7: 0.25,
      color_a: "palette:3",
      color_b: "#ff8800",
      colors: [{ at: 0, color: "palette:0" }, { at: 1, color: "#ff8800" }],
      image: "artwork",
    });
    // What the document holds comes out as the numbers the author wrote.
    const values = startValues(params);
    const number = (i: number, part = 0) => fromSlot(params[i], values[params[i].slots[part]] as number, part);
    expect([number(0), number(1), number(3), number(4), number(5), number(5, 1)]).toEqual([1.5, 5, 1, 1, 0.5, -0.5]);
  });

  it("goes there and back", () => {
    const float = { type: "float", min: [-2], max: [6] } as DeclaredParam;
    for (const x of [-2, 0, 3.25, 6]) expect(fromSlot(float, toSlot(float, x))).toBeCloseTo(x, 5);
    const list = { type: "choice", min: [0], max: [2], choices: [{ value: 7, label: "a" }, { value: 1, label: "b" }, { value: 4, label: "c" }] } as DeclaredParam;
    for (const x of [7, 1, 4]) expect(fromSlot(list, toSlot(list, x))).toBe(x);
    expect(fromSlot(list, 1)).toBe(4);
  });

  it("keeps places that are named, and says when there are too many", () => {
    const { params, problems } = declared("uniform float a; // @p3 0..1\nuniform float b;\nuniform float c; // @p1\nuniform float d; // @p2");
    expect(params.map((p) => p.slots[0])).toEqual(["p3", "p1", "p2"]);
    expect(problems.map((p) => p.message)).toEqual(["“p1” can’t be used for “c”."]);
    const many = declared(Array.from({ length: 14 }, (_, i) => `uniform float v${i};`).join("\n"));
    expect(many.params).toHaveLength(12);
    expect(many.problems.map((p) => p.line)).toEqual([13, 14]);
  });

  it("uses parameters the layer has", () => {
    const keys = PARAMS.map((p) => p.key) as string[];
    const all = declared([...Array.from({ length: 12 }, (_, i) => `uniform float v${i};`), ...Array.from({ length: 4 }, (_, i) => `uniform vec4 c${i};`)].join("\n"));
    for (const p of all.params) for (const slot of p.slots) expect(keys).toContain(slot);
    expect(keys).toEqual(expect.arrayContaining(["colors", "image", "image_b"]));
  });
});

describe("Sonara's own code", () => {
  it("reads the starter", () => {
    const plan = planShader(STARTER);
    expect(plan).toMatchObject({ dialect: "sonara", issues: [], notes: [], grid: null });
    expect(plan.passes).toHaveLength(1);
    expect(plan.params.map((p) => p.name)).toEqual(["rings", "softness"]);
    // The layer's own values are what the code starts with.
    const values = Object.fromEntries(PARAMS.map((p) => [p.key, p.default]));
    expect(startValues(plan.params)).toEqual({ p1: values.p1, p2: values.p2 });
  });

  it("cuts passes, with the lines where they were", () => {
    const code = `float shared() { return 0.5; }\n#pragma pass trail 0.5\nvec4 draw(vec2 uv) { return texture(trail, uv) * decay(1.0); }\n#pragma pass main\n${DRAW.replace("uv, 0.0", "texture(trail, uv).rg, shared()")}`;
    const plan = planShader(code);
    expect(plan.issues).toEqual([]);
    expect(plan.passes.map((p) => [p.name, p.scale, p.feedback])).toEqual([["trail", 0.5, true], ["main", 1, false]]);
    expect(plan.passes[0].body.split("\n").map(Boolean)).toEqual([true, false, true, false, false]);
    expect(plan.passes[1].body.split("\n").map(Boolean)).toEqual([true, false, false, false, true]);
    expect(plan.passes[1].before).toContain("uniform sampler2D trail;");
    expect(plan.cost.reads).toBe(1.25);
  });

  it("knows a picture that reads its last one, and a grid", () => {
    expect(planShader("vec4 draw(vec2 uv) { return previous(uv) * 0.9; }").passes[0]).toMatchObject({ feedback: true, before: expect.stringContaining("uPrevious") });
    const plan = planShader(`#pragma vertex 32 16\nvec4 place(vec2 uv) { return vec4(uv, 0.0, 1.0); }\n#pragma pass main\nvec4 draw(vec2 uv) { return vData; }`);
    expect(plan.issues).toEqual([]);
    expect(plan.grid).toMatchObject({ columns: 32, rows: 16 });
  });

  it("lets loops count up to declared numbers", () => {
    expect(planShader("uniform int steps; // 8..90 = 40\nvec4 draw(vec2 uv) { float a = 0.0; for (int i = 0; i < steps; i++) a += 0.01; return vec4(a); }")).toMatchObject({ issues: [], cost: { rounds: 90 } });
  });

  it("says what can't work", () => {
    expect(issues("float f() { return 1.0; }")).toEqual(["1: The code needs a function “vec4 draw(vec2 uv)”."]);
    expect(issues(`#pragma pass a\n${DRAW}`)).toEqual(["1: The pass that draws the picture is missing: #pragma pass main"]);
    expect(issues(`#pragma pass noise\n${DRAW}\n#pragma pass main\n${DRAW}`)[0]).toMatch(/^1: “noise” is the name of something else/);
    expect(issues(`#pragma pass a 3\n${DRAW}\n#pragma pass a\n${DRAW}\n#pragma pass main\n${DRAW}`)).toEqual(["1: The size of a pass goes from 0.02 to 1.", "3: There are two passes with the name “a”."]);
    expect(issues([..."abcd", "main"].map((n) => `#pragma pass ${n}\n${DRAW}`).join("\n"))).toEqual(["9: 4 passes are possible, this has 5."]);
    expect(issues(`#pragma vertex 9000 9\nvec4 place(vec2 uv) { return vec4(uv, 0.0, 1.0); }\n#pragma pass main\n${DRAW}`)).toEqual(["1: The grid needs two whole numbers up to 256: #pragma vertex 96 64"]);
    expect(issues(`#pragma vertex 9 9\nvec4 place(vec2 uv) { return vec4(uv, 0.0, 1.0); }\n#pragma pass main\nvec4 draw(vec2 uv) { return previous(uv); }`)).toEqual([expect.stringContaining("can’t be used together")]);
    // An error in the shared part appears once, not once per pass.
    expect(issues(`void f() { while (true) {} }\n#pragma pass a\nvec4 draw(vec2 uv) { f(); return vec4(0.0); }\n#pragma pass main\nvec4 draw(vec2 uv) { f(); return texture(a, uv); }`)).toEqual([expect.stringMatching(/^1: “while” can run forever/)]);
  });
});

describe("Shadertoy code", () => {
  const toy = (body: string, before = "") => `${before}\nvoid mainImage(out vec4 fragColor, in vec2 fragCoord) {\n  vec2 uv = fragCoord / iResolution.xy;\n${body}\n}`;

  it("is recognized and left as it is", () => {
    const code = toy("  fragColor = texture(iChannel0, uv);");
    const plan = planShader(code);
    expect(plan).toMatchObject({ dialect: "shadertoy", issues: [], channels: ["audio", "none", "none", "none"], notes: [] });
    expect(plan.passes[0]).toMatchObject({ raw: true, body: code, feedback: false });
  });

  it("refuses a shader that grows too long once, without reading it again for every limit on its loops", () => {
    const grow = ["#define G0 a a a a a a a a", ...[1, 2, 3, 4].map((i) => `#define G${i} ${Array(8).fill(`G${i - 1}`).join(" ")}`), "#define G5 G4 G4 G4", "#define F(x) 1"];
    const start = performance.now();
    const plan = planShader(toy("  float k = 0.0;\n" + "k+=F(G5);\n".repeat(6000) + "  fragColor = vec4(k);", grow.join("\n")));
    expect(performance.now() - start).toBeLessThan(200);
    expect(plan.issues.map((i) => i.code)).toEqual(["size"]);
    // A loop without an end and functions that grow too long: what the first reading found stays, nothing was guarded.
    const calls = Array.from({ length: 40 }, (_, i) => `float f${i + 1}(float x) { return f${i}(x) + f${i}(x + 1.0); }`).join("\n");
    const report = checkForeign(toy("  while (true) {}\n  fragColor = vec4(f40(1.0));", `float f0(float x) { return x; }\n${calls}`), { entry: ["mainImage"] });
    expect(report.issues.map((i) => i.code).sort()).toEqual(["endless", "size"]);
    expect(report.guarded).toEqual([]);
  });

  it("guesses what channels show, and lets the text say it", () => {
    const code = toy("  fragColor = texture(iChannel1, uv) + texture(iChannel2, uv);");
    expect(planShader(code)).toMatchObject({ channels: ["none", "cover", "noise", "none"], notes: [expect.stringContaining("iChannel2 shows noise")] });
    const changed = setChannel(setChannel(code, 2, "last"), 1, "audio");
    expect(planShader(changed)).toMatchObject({ channels: ["none", "audio", "last", "none"], notes: [], passes: [{ feedback: true }] });
    expect(setChannel(changed, 2, "cover").match(/#pragma/g)).toHaveLength(2);
    expect(planShader(`#pragma iChannel0 cube\n${code}`).issues[0].message).toContain("“cube” isn’t one of them");
  });

  it("gives loops without an end a limit and keeps the text compilable", () => {
    const plan = planShader(toy("  float a = 0.0;\n  while (a < uv.x) a += 0.01;\n  fragColor = vec4(a);", "#define T iTime"));
    expect(plan.issues).toEqual([]);
    expect(plan.notes).toEqual(["The loop in line 5 has no fixed end and stops after a while."]);
    expect(plan.passes[0].before).toMatch(/int sonaraRounds0;\n$/);
    // Loops in loops get fewer rounds each, so all together stay possible.
    const nested = planShader(toy("  float a = 0.0;\n  while (a < uv.x) while (a < uv.y) while (a < 0.5) a += 0.01;\n  fragColor = vec4(a);"));
    expect(nested.issues).toEqual([]);
    expect(nested.cost.rounds).toBeLessThan(65_536);
  });

  it("knows the usual idioms", () => {
    const golf = "void mainImage(out vec4 O, vec2 I) { O *= 0.; vec2 r = iResolution.xy; for (float i = 0., z = 0., d; i++ < 7e1; z += d) { vec3 p = z * normalize(vec3(I + I, 0) - r.xyy); d = .01 + abs(p.y) * .1; O += 1. / d; } O = tanh(O / 1e4); }";
    expect(planShader(golf)).toMatchObject({ issues: [], notes: [], cost: { rounds: 70 } });
    const zero = toy("  float s = 0.0;\n  for (int m = ZERO; m < AA; m++) for (int n = ZERO; n < AA; n++) s += 0.1;\n  fragColor = vec4(s);", "#define AA 2\n#define ZERO (min(iFrame,0))");
    expect(planShader(zero)).toMatchObject({ issues: [], notes: [], cost: { rounds: 6 } });
    expect(planShader(toy("  fragColor = texture2D(iChannel0, uv + iGlobalTime);")).passes[0].before).toContain("#define iGlobalTime iTime");
  });

  it("reads tabs as passes", () => {
    const code = `float k() { return 1.0; }\n#pragma pass BufferA\n#pragma iChannel0 BufferA\n${toy("  fragColor = texture(iChannel0, uv) * k();")}\n#pragma pass main\n${toy("  fragColor = texture(iChannel0, uv);")}`;
    expect(planShader(code)).toMatchObject({ issues: [], channels: ["pass:BufferA", "none", "none", "none"], passes: [{ name: "BufferA", feedback: true }, { name: "main", feedback: false }] });
  });
});

describe("ISF code", () => {
  const isf = (header: object, body = "void main() { gl_FragColor = vec4(isf_FragNormCoord, 0.0, 1.0); }") => `/*${JSON.stringify(header, null, 1)}*/\n${body}`;

  it("turns inputs into parameters", () => {
    const plan = planShader(
      isf({
        INPUTS: [
          { NAME: "amount", TYPE: "float", MIN: 1, MAX: 3, DEFAULT: 2, LABEL: "How much" },
          { NAME: "on", TYPE: "bool", DEFAULT: 1 },
          { NAME: "kind", TYPE: "long", VALUES: [5, 6], LABELS: ["Five", "Six"], DEFAULT: 6 },
          { NAME: "spot", TYPE: "point2D", MIN: [0, 0], MAX: [10, 20], DEFAULT: [5, 5] },
          { NAME: "tone", TYPE: "color", DEFAULT: [1, 0.5, 0, 1] },
          { NAME: "inputImage", TYPE: "image" },
          { NAME: "hit", TYPE: "event" },
          { NAME: "fft", TYPE: "audioFFT" },
        ],
      }),
    ) as IsfPlan;
    expect(plan).toMatchObject({ dialect: "isf", issues: [], sound: { fft: "audioFFT" } });
    expect(startValues(plan.params)).toEqual({ p1: 0.5, p2: 1, p3: 0.75, p4: 0.5, p5: 0.25, color_a: "#ff8000", image: "artwork" });
    expect(plan.params[0].label).toBe("How much");
  });

  it("keeps what doesn't fit at the author's value", () => {
    const plan = planShader(isf({ INPUTS: Array.from({ length: 14 }, (_, i) => ({ NAME: `v${i}`, TYPE: "float", DEFAULT: 0.25 })) }, "void main() { float s = 0.0; for (float i = 0.0; i < v13 * 40.0; i++) s += 0.1; gl_FragColor = vec4(s); }"));
    expect(plan.issues).toEqual([]);
    expect(plan.cost.rounds).toBe(10);
    expect(plan.passes[0].before).toContain("const float v13 = float(0.250000);");
    expect(plan.notes[0]).toContain("v12, v13 stay as the author set them");
  });

  it("has passes with sizes, and knows what each costs", () => {
    const body = "void main() { if (PASSINDEX == 0) { gl_FragColor = IMG_THIS_PIXEL(small); } else { vec4 s = vec4(0.0); for (int i = 0; i < 9; i++) s += IMG_NORM_PIXEL(small, vec2(float(i) / 9.0)); gl_FragColor = s; } }";
    const plan = planShader(isf({ PASSES: [{ TARGET: "small", WIDTH: "$WIDTH/16.0", HEIGHT: 32, PERSISTENT: true }, {}] }, body));
    expect(plan.passes.map((p) => [p.name, p.feedback, p.cost.reads])).toEqual([["small", true, 1], ["main", false, 9]]);
    expect(plan.passes[0].size?.width?.map((t) => t.text).join("")).toBe("$WIDTH/16.0");
  });

  it("copes with older GLSL and careless JSON", () => {
    const plan = planShader(`/*{ "INPUTS": [ { "NAME": "x", "TYPE": "float", }, ], }*/\nfloat wave = sin(TIME), half_wave = 0.5;\nfloat sign(vec2 a, vec2 b) { return a.x - b.y; }\nvoid main() { vec4 sample = vec4(wave * x); gl_FragColor = sample * sign(vec2(1.0), vec2(0.0)); }`);
    expect(plan.issues).toEqual([]);
    expect(plan.passes[0].before).toMatch(/#define sample isf_sample[\s\S]*#define sign isf_sign/);
    expect(plan.passes[0].main).toContain("wave = sin ( TIME );");
    expect(plan.passes[0].body.split("\n")[1]).toBe("float wave            , half_wave = 0.5;");
  });

  it("says what isn't possible", () => {
    expect(issues("/*{ nonsense }*/ void main() {}")).toEqual(["1: The description in the first comment isn’t valid JSON."]);
    expect(issues(isf({}, "varying vec2 left;\nvoid main() { gl_FragColor = vec4(left, 0.0, 1.0); }"))[0]).toContain("needs a second file");
    expect(planShader(isf({ IMPORTED: { logo: { PATH: "../logo.png" } } })).notes[0]).toContain("pictures of its own");
  });
});

describe("first values outside of functions", () => {
  it("move only when they aren't constant", () => {
    const text = "const float A = 2.0;\nfloat b = A * 3.0;\nvec2 c = vec2(b, TIME), d = c * 2.0;\nfloat f(float x) { float y = TIME; return y; }\n#if 1\nfloat e = TIME;\n#endif";
    const { text: changed, first } = liftGlobals(text);
    expect(first).toBe("c = vec2 ( b , TIME ); d = c * 2.0;");
    expect(changed.split("\n")).toHaveLength(7);
    expect(changed).toContain("float b = A * 3.0;");
    expect(changed).toContain("float y = TIME;");
    expect(checkShader(changed).issues).toEqual([]);
  });
});

describe("sound for shaders from elsewhere", () => {
  it("gives the numbers of an AnalyserNode", () => {
    const frame = createFrame(4096);
    frame.hasSpectrum = frame.hasWaveform = true;
    // A tone of −20 dB at 1 kHz: −33.6 dB there, so 0.95 of the way from −100 to −30.
    const bin = Math.round(1000 / (24_000 / frame.bins));
    frame.spectrum[bin] = dbToSpectrum(-20);
    const levels = new ToyLevels();
    for (let i = 0; i < 120; i += 1) levels.update(frame, frame.spectrum, 1 / 60);
    const at = levels.values.indexOf(Math.max(...levels.values));
    expect((at * 44_100) / 2048).toBeGreaterThan(960);
    expect((at * 44_100) / 2048).toBeLessThan(1040);
    expect(levels.values[at]).toBeCloseTo((100 - 20 - 13.56) / 70, 2);
    // After one frame of silence 0.8 of the amplitude is left: 1.94 dB less.
    frame.spectrum[bin] = 0;
    const before = levels.values[at];
    levels.update(frame, frame.spectrum, 1 / 60);
    expect((before - levels.values[at]) * 70).toBeCloseTo(1.94, 1);
    const wave = new Float32Array(SOUND_WIDTH);
    toyWave(frame, frame.waveform, wave);
    expect(new Set(wave)).toEqual(new Set([0.5]));
  });

  it("has noise in which red is green a step further", () => {
    const n = toyNoise(64);
    const at = (x: number, y: number, c: number) => n[((y % 64) * 64 + (x % 64)) * 4 + c];
    for (const [x, y] of [[0, 0], [31, 60], [50, 7]]) expect(at(x, y, 0)).toBe(at(x + 37, y + 17, 1));
    const mean = n.reduce((sum, v) => sum + v, 0) / n.length;
    expect(Math.abs(mean - 127.5)).toBeLessThan(3);
  });
});

describe("how much of the resolution fits", () => {
  it("follows what was measured", () => {
    const pixels = 1920 * 1080;
    expect(scaleFor(0, pixels, 60)).toBe(1);
    expect(scaleFor(9 / pixels, pixels, 60)).toBe(1);
    expect(scaleFor(30 / pixels, pixels, 60)).toBe(0.5);
    expect(scaleFor(30 / pixels, pixels, 30)).toBe(0.7);
    expect(scaleFor(1000 / pixels, pixels, 60)).toBe(0.25);
    expect(scaleFor(5000 / pixels, pixels, 60)).toBe(0);
  });
});
