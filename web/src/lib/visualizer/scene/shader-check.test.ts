import { describe, expect, it } from "vitest";
import { checkShader, rangeOf, SHADER_LIMITS, tokenize, type Token } from "./shader-check";

const draw = (body: string, before = "") => `${before}\nvec4 draw(vec2 uv) {\n  float sum = 0.0;\n${body}\n  return vec4(sum);\n}\n`;
const codes = (text: string, options = {}) => checkShader(text, options).issues.map((i) => `${i.line} ${i.code}`);
const rounds = (body: string, before = "", options = {}) => {
  const { cost, issues } = checkShader(draw(body, before), options);
  return issues.length ? issues.map((i) => i.code).join() : cost.rounds;
};

describe("reading GLSL", () => {
  it("splits text into words, with lines, without comments", () => {
    const words = tokenize("a = 1.5e-3; // no\n/* x\ny */ b+=.5;\n#define N \\\n 4\nc") as Token[];
    expect(words.map((w) => ("text" in w ? w.text : `#${(w as { name: string }).name}`))).toEqual(["a", "=", "1.5e-3", ";", "b", "+=", ".5", ";", "#define", "c"]);
    expect(words.at(-1)!.line).toBe(6);
  });

  it("works out between which numbers a sum lies", () => {
    const at = (text: string) => rangeOf(tokenize(text) as Token[], (name) => (name === "uDetail" ? [0.25, 2] : undefined));
    expect(at("2 * (3 + 4) - 1")).toEqual([13, 13]);
    expect(at("int(uDetail * 32.0)")).toEqual([8, 64]);
    expect(at("min(anything, 40)")[1]).toBe(40);
    expect(at("clamp(anything, 2.0, 8.0)")).toEqual([2, 8]);
    expect(at("anything.x")).toEqual([-Infinity, Infinity]);
    expect(at("1 << 5")).toEqual([32, 32]);
    expect(at("uDetail > 0.1 ? 10 : 99")).toEqual([10, 10]);
    expect(at("0x10u")).toEqual([16, 16]);
  });
});

describe("loops", () => {
  it.each([
    ["for (int i = 0; i < 64; i++) sum += 1.0;", 64],
    ["for (int i = 0; i <= 64; ++i) sum += 1.0;", 65],
    ["for (float t = 0.0; t < 1.0; t += 0.01) sum += t;", 100],
    ["for (int i = 40; i >= 0; i--) sum += 1.0;", 41],
    ["for (float s = 1.0; s < 100.0; s *= 2.0) sum += 1.0;", 7],
    ["for (float s = 1.0; s > 0.01; s = s * 0.5) sum += 1.0;", 7],
    ["for (int i = 0; 10 > i; i = i + 3) sum += 1.0;", 4],
    ["for (int i = 0; i != 12; i += 4) sum += 1.0;", 3],
    ["for (int i = 0; i < N * 2 && sum < 5.0; i++) sum += 1.0;", 32],
    ["const int M = N + 1; for (int i = 0; i < M; i++) sum += 1.0;", 17],
    ["int steps = 20; for (int i = 0; i < steps; i++) sum += 1.0;", 20],
    ["for (int i = 0; i < int(uDetail * 32.0); i++) sum += 1.0;", 64],
    ["for (float i = 0.0; i++ < 3e1;) sum += i;", 30],
    ["float i, z; for (; i++ < 9.0; z += sum) sum += z;", 9],
    ["for (int i = 0; i < 100; i++) { if (i > 4) break; i += 1; }", 100],
  ])("counts %s", (body, n) => {
    expect(rounds(body, "#define N 16", { ranges: { uDetail: [0.25, 2] } })).toBe(n);
  });

  it("multiplies loops in loops, also through functions and their arguments", () => {
    expect(rounds("for (int i = 0; i < 10; i++) for (int j = 0; j < 10; j++) sum += 1.0;")).toBe(110);
    expect(rounds("for (int i = 0; i < 10; i++) { for (int i = 0; i < 5; i++) sum += 1.0; }")).toBe(60);
    const noise = "float octaves(vec2 p, int n) { float s = 0.0; for (int i = 0; i < n; i++) s += p.x; return s; }";
    expect(rounds("for (int i = 0; i < 10; i++) sum += octaves(uv, 4) + octaves(uv, 6);", noise)).toBe(110);
    expect(rounds("sum = octaves(uv, int(uv.x));", noise)).toBe("endless");
  });

  it.each([
    "while (sum < 1.0) sum += 0.1;",
    "do { sum += 0.1; } while (sum < 1.0);",
    "for (;;) { sum += 1.0; if (sum > 5.0) break; }",
    "for (int i = 0; i < int(uv.x * 100.0); i++) sum += 1.0;",
    "for (int i = 0; i < 10; i--) sum += 1.0;",
    "for (int i = 0; i < 10; i++) { i--; }",
    "for (int i = 0; i < 10; i++) i = 0;",
    "for (float t = 0.0; t < 1.0; t += uv.x) sum += 1.0;",
    "for (int i = 0; i < 10 || sum < 1.0; i++) sum += 1.0;",
    "for (float t = 1.0; t < 5.0; t *= 1.0) sum += 1.0;",
    "LOOP sum += 1.0;",
    "for (int i = 0; i < 10; i++) back(i);",
  ])("refuses %s", (body) => {
    expect(rounds(body, "#define LOOP while (true)\nvoid back(inout int n) { n -= 1; }")).toBe("endless");
  });

  it("says where, in words", () => {
    const { issues } = checkShader("vec4 draw(vec2 uv) {\n  float a = 0.0;\n  while (a < 1.0) a += 0.1;\n  return vec4(a);\n}");
    expect(issues).toEqual([{ line: 3, code: "endless", message: "“while” can run forever. Use a loop with a fixed number of rounds: for (int i = 0; i < 64; i++)." }]);
  });

  it("gives loops from elsewhere a limit, without moving a line", () => {
    const text = "#define T 1\nvoid mainImage(out vec4 c, in vec2 p) {\n  float a = 0.0;\n  if (p.x > 1.0) while (a < p.y) { a += 0.1;\n    do a += 0.1; while (a < 9.0); }\n  else for (;;) if ((a += 1.0) > 5.0) break;for(int i=0;i<int(p.x);i++)a+=1.;\n  c = vec4(a);\n}";
    const { issues, text: changed, guarded, counters, cost } = checkShader(text, { guard: 100 });
    expect(issues).toEqual([]);
    expect(guarded).toEqual([4, 5, 6]);
    expect(counters).toBe("int sonaraRounds0,sonaraRounds1,sonaraRounds2,sonaraRounds3;");
    expect(changed.split("\n")).toHaveLength(text.split("\n").length);
    expect(changed).toContain("{sonaraRounds1=0;while ((a < p.y)&&sonaraRounds1++<100) { a += 0.1;");
    expect(changed).toContain("{sonaraRounds0=0;do a += 0.1; while ((a < 9.0)&&sonaraRounds0++<100);}");
    expect(changed).toContain("else {sonaraRounds2=0;for (;sonaraRounds2++<100;) if ((a += 1.0) > 5.0) break;}{sonaraRounds3=0;for(int i=0;(i<int(p.x))&&sonaraRounds3++<100;i++)a+=1.;}");
    expect(cost.rounds).toBeGreaterThan(100 * 100);
    // What came out is something the check itself accepts as it is, apart from the counters it can't know.
    expect(checkShader(text, { guard: 100 }).text).toBe(changed);
  });
});

describe("what it costs", () => {
  it("counts texture reads and sums", () => {
    const one = checkShader(draw("for (int i = 0; i < 8; i++) sum += texture(uArtwork, uv).r * noise(uv);"), { known: { noise: { work: 40 } } }).cost;
    expect(one).toMatchObject({ rounds: 8, reads: 8 });
    expect(one.work).toBeGreaterThan(8 * 45);
    // Of two ways only the more expensive one.
    expect(checkShader(draw("if (uv.x > 0.5) sum += texture(a, uv).r; else { sum += texture(a, uv).r; sum += texture(a, uv).g; }")).cost.reads).toBe(2);
  });

  it("refuses what is far too much", () => {
    expect(codes(draw("for (int i = 0; i < 1000; i++) for (int j = 0; j < 1000; j++) sum += 1.0;"))).toEqual(["2 rounds"]);
    expect(codes(draw("for (int i = 0; i < 5000; i++) sum += texture(a, uv).r;"))).toEqual(["2 reads"]);
    expect(codes(draw("float list[100000]; sum = list[3];"))).toEqual(["4 array"]);
    expect(codes(`// ${"x".repeat(70_000)}`)).toEqual(["1 length"]);
  });

  it("notices text that grows without end when it's written out", () => {
    const macros = Array.from({ length: 30 }, (_, i) => `#define A${i + 1} A${i} A${i}`).join("\n");
    expect(codes(`#define A0 +1.0\n${macros}\n${draw("sum = 0.0 A30;")}`)).toEqual([expect.stringContaining("size")]);
    const calls = Array.from({ length: 40 }, (_, i) => `float f${i + 1}(float x) { return f${i}(x) + f${i}(x + 1.0); }`).join("\n");
    expect(codes(`float f0(float x) { return x; }\n${calls}\n${draw("sum = f40(1.0);")}`)).toEqual([expect.stringContaining("size")]);
  });

  it("counts the work of writing out arguments too, also of those the macro throws away", () => {
    // 98,304 words in G5, given to a macro that drops them, 6,000 times: once took 20 s and found nothing.
    const grow = ["#define G0 a a a a a a a a", ...[1, 2, 3, 4].map((i) => `#define G${i} ${Array(8).fill(`G${i - 1}`).join(" ")}`), "#define G5 G4 G4 G4", "#define F(x) 1"];
    const text = draw("float k = 0.0;\n" + "k+=F(G5);\n".repeat(6000), grow.join("\n"));
    expect(text.length).toBeLessThan(64 * 1024);
    const start = performance.now();
    const { issues } = checkShader(text);
    expect(performance.now() - start).toBeLessThan(200);
    expect(issues).toEqual([{ line: expect.any(Number), code: "size", message: expect.stringContaining("far too long") }]);
    expect(issues[0].line).toBeGreaterThan(10);
    // The same few words, only a few times: that is fine.
    expect(codes(draw("float k = F(G1) + F(G2);", grow.join("\n")))).toEqual([]);
  });

  it("only counts what runs", () => {
    expect(checkShader(draw("sum = 1.0;", "float unused(vec2 p) { while (true) {} return 0.0; }")).issues).toEqual([]);
    expect(checkShader(draw("#ifdef SLOW\nwhile (true) {}\n#else\nsum = 1.0;\n#endif")).issues).toEqual([]);
    expect(checkShader(draw("if (PASS == 1) { while (true) {} } else if (PASS == 0) sum += texture(a, uv).r; else sum += fbm(uv);"), { defines: { PASS: 0 } })).toMatchObject({ issues: [], cost: { reads: 1 } });
    expect(codes(draw("#if QUALITY > 1\nwhile (true) {}\n#endif"), { defines: { QUALITY: 2 } })).toEqual(["5 endless"]);
  });
});

describe("what isn't possible", () => {
  it("names it and its line", () => {
    expect(codes("#version 300 es\n#extension GL_OES_standard_derivatives : enable\nvec4 draw(vec2 uv) { return vec4(0.0); }")).toEqual(["1 directive", "2 directive"]);
    expect(codes("float f(float x) { return g(x); }\nfloat g(float x) { return f(x); }\nvec4 draw(vec2 uv) { return vec4(f(1.0)); }")).toEqual([expect.stringContaining("recursion")]);
    expect(codes("float f(float x) { return x; }\nfloat f(vec2 x) { return f(x.x) + f(x.y); }\nvec4 draw(vec2 uv) { return vec4(f(uv)); }")).toEqual([]);
    expect(codes("vec4 draw(vec2 uv) {\n  return vec4(0.0;\n}")).toEqual(["2 brackets"]);
    expect(codes("vec4 draw(vec2 uv) { return vec4(0.0);")).toEqual(["1 brackets"]);
  });

  it("never throws, whatever it's given", () => {
    const pieces = ["for", "while", "(", ")", "{", "}", ";", "#define", "#if", "\n", "A", "i", "<", "1", "++", "int", ",", "=", "if", "else", "do", "[", "]", ".", "float", "?", ":", "#endif", "/*", "//", "\\", "draw"];
    let seed = 7;
    const next = () => (seed = (seed * 48_271) % 2_147_483_647);
    for (let n = 0; n < 3000; n += 1) {
      const text = Array.from({ length: next() % 60 }, () => pieces[next() % pieces.length]).join(next() % 2 ? " " : "");
      const { cost, issues } = checkShader(next() % 2 ? text : draw(text), { guard: next() % 2 ? 50 : 0 });
      expect(Number.isNaN(cost.rounds + cost.reads + cost.work)).toBe(false);
      for (const issue of issues) expect(issue.line).toBeGreaterThan(0);
    }
    expect(checkShader(`vec4 draw(vec2 uv) { ${"if (true) ".repeat(20_000)} ; }`).issues).toHaveLength(1);
    expect(checkShader(draw(`sum = ${"(".repeat(6000)}1.0${")".repeat(6000)};`)).cost.rounds).toBe(0);
    expect(SHADER_LIMITS.rounds).toBeGreaterThan(10_000);
  });
});
