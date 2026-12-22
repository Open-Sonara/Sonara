import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { fakeCanvases, StageBench, type FakeCanvases } from "../../render/testing";

let canvases: FakeCanvases;
let bench: StageBench;
const start = (options: Parameters<typeof fakeCanvases>[0] = {}) => {
  canvases = fakeCanvases(options);
  bench = new StageBench({ backend: "webgl2" });
};
beforeEach(() => start());
afterEach(() => {
  bench.stage.dispose();
  for (const { alive } of canvases.gl) expect([...alive]).toEqual([]);
  // Every draw had the frame's numbers bound: a driver refuses one without (and Chromium says so in the console).
  for (const { unbound } of canvases.gl) expect(unbound).toBe(0);
  canvases.restore();
});

const doc = (code: string, params: Record<string, unknown> = {}) => ({ format: "sonara.visualizer.preset", version: 1, meta: { name: "Code" }, scene: { layers: [{ id: "code", type: "shader", params: { code, ...params } }] } });
const show = (code: string, params?: Record<string, unknown>) => bench.stage.show(doc(code, params), { deliberate: true });

describe("a shader layer", () => {
  it.each([
    ["one pass", "uniform sampler2D photo; // = cover\nuniform vec4 tint;\nuniform vec2 at;\nuniform int n; // a | b\nvec4 draw(vec2 uv) { return picture(photo, uv + at) * tint * band(n); }", 1],
    ["its last picture", "vec4 draw(vec2 uv) { return previous(uv) * decay(0.5) + spectrum(uv.x); }", 2],
    ["passes", "#pragma pass small 0.25\nvec4 draw(vec2 uv) { return texture(small, uv); }\n#pragma pass wide 0.1\nvec4 draw(vec2 uv) { return texture(small, uv); }\n#pragma pass main\nvec4 draw(vec2 uv) { return texture(wide, uv); }", 3],
    ["a grid", "#pragma vertex 20 10\nvec4 place(vec2 uv) { return vec4(uv, 0.0, 1.0); }\n#pragma pass main\nvec4 draw(vec2 uv) { return vData; }", 1],
  ])("draws %s", async (_, code, perFrame) => {
    expect(await show(code, { image: "artwork" })).toMatchObject({ shown: true, problems: [] });
    bench.frames(1);
    const before = canvases.gl[0].draws;
    bench.frames(100);
    // The layer's own, and what every picture takes: placing it, eight passes of the limiter, its small copy.
    expect((canvases.gl[0].draws - before) / 100).toBeCloseTo(perFrame + 10, 0);
    bench.resize(200, 700);
    bench.stage.setQuality("battery");
    bench.frames(20);
    expect(bench.stage.status.problems).toEqual([]);
  });

  it("says in which lines the mistakes are, before the driver sees them", async () => {
    const { shown, problems } = await show("vec4 draw(vec2 uv) {\n  while (true) {}\n  return vec4(0.0);\n}");
    expect(shown).toBe(false);
    expect(problems[0]).toMatchObject({ code: "shader", lines: [{ line: 2, message: expect.stringContaining("can run forever") }] });
  });

  it("passes on what the driver says", async () => {
    canvases.restore();
    start({ refuse: "wrongWord" });
    const { problems } = await show("vec4 draw(vec2 uv) {\n  return vec4(wrongWord);\n}");
    expect(problems[0]).toMatchObject({ code: "shader", lines: [{ line: 3, message: expect.stringContaining("undeclared") }] });
  });

  it("starts again with new code, not with a new value", async () => {
    await show("uniform float a;\nvec4 draw(vec2 uv) { return vec4(a); }");
    expect(bench.stage.set("layers.code.params.p1", 0.8)).toBe(true);
    bench.frames(2);
    expect(bench.stage.status).toMatchObject({ state: "running", problems: [] });
  });
});
