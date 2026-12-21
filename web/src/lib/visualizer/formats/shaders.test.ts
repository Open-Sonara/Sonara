import { afterEach, describe, expect, it } from "vitest";
import { fakeCanvases, StageBench } from "../render/testing";
import { normalize } from "../scene/normalize";
import { exportIsf, importIsf } from "./isf";
import { creditsOf } from "./shader";
import { exportShadertoy, importShadertoy } from "./shadertoy";

const TOY = `// Slow waves
// Created by Somebody Kind - 2024
void mainImage(out vec4 fragColor, in vec2 fragCoord)
{
    vec2 uv = fragCoord / iResolution.xy;
    float level = texture(iChannel0, vec2(uv.x, 0.25)).x;
    vec4 old = texture(iChannel2, uv);
    fragColor = vec4(vec3(level * smoothstep(0.0, 0.1, uv.y)) + iMouse.xyz * 0.0 + old.rgb, iDate.x);
}
`;
const ISF = `/*{
  "CREDIT": "by Somebody Else", "DESCRIPTION": "Dots from the bass", "CATEGORIES": ["Generator", "Audio"],
  "INPUTS": [
    { "NAME": "size", "TYPE": "float", "MIN": 0.0, "MAX": 4.0, "DEFAULT": 1.0 },
    { "NAME": "spot", "TYPE": "point2D" },
    { "NAME": "tone", "TYPE": "color", "DEFAULT": [1.0, 0.5, 0.0, 1.0] },
    { "NAME": "inputImage", "TYPE": "image" },
    { "NAME": "hit", "TYPE": "event" },
    { "NAME": "fft", "TYPE": "audioFFT" },
    { "NAME": "wave", "TYPE": "audio" }
  ],
  "PASSES": [ { "TARGET": "last", "PERSISTENT": true, "WIDTH": "$WIDTH / (1.0 + $size)", "HEIGHT": "$HEIGHT/2.0" }, { "TARGET": "shown" } ]
}*/
// License: MIT
void main() {
  if (PASSINDEX == 0) gl_FragColor = IMG_THIS_PIXEL(last) * 0.9 + IMG_NORM_PIXEL(fft, vec2(isf_FragNormCoord.x, 0.0)) * (hit ? 1.0 : 0.5);
  else gl_FragColor = IMG_NORM_PIXEL(last, isf_FragNormCoord) * tone * size + IMG_THIS_PIXEL(inputImage) + IMG_NORM_PIXEL(wave, spot) + DATE;
}
`;

describe("a Shadertoy shader", () => {
  it("comes in as a preset and goes out as it was", () => {
    const result = importShadertoy(TOY, { name: "Waves" });
    expect(result).toMatchObject({ problems: [], compatibility: "partly", changes: [], channels: ["audio", "none", "noise", "none"] });
    expect(result.preset?.meta).toMatchObject({ name: "Waves", author: "Somebody Kind", license: "" });
    expect(result.preset?.accessibility).toMatchObject({ flashing: "strong", motion: "high" });
    expect(result.notes.join(" ")).toMatch(/iChannel2 shows noise.*mouse.*may not share/);
    expect(normalize(result.preset).doc).toEqual(result.preset);
    expect(exportShadertoy(result.preset!)).toBe(TOY);
  });

  it("keeps a license that is there, and doesn't warn then", () => {
    const { preset, notes } = importShadertoy(`// License: CC0\n${TOY}`);
    expect(preset?.meta.license).toBe("CC0-1.0");
    expect(notes.join()).not.toContain("license");
    expect(importShadertoy(TOY, { license: "MIT", author: "Me" }).preset?.meta).toMatchObject({ license: "MIT", author: "Me" });
  });

  it("can have tabs and other channels", () => {
    const { preset, problems, channels } = importShadertoy(TOY, { tabs: [{ name: "Common", code: "float k() { return 1.0; }" }, { name: "Buffer A", code: TOY }], channels: { 2: "pass:BufferA" } });
    expect(problems).toEqual([]);
    expect(channels[2]).toBe("pass:BufferA");
    expect(exportShadertoy(preset!)).not.toContain("#pragma iChannel");
  });

  it("says what is wrong with other text", () => {
    expect(importShadertoy("hello")).toMatchObject({ preset: null, compatibility: "none" });
    const broken = importShadertoy(TOY.replace("vec4 old", "float a[90000]; vec4 old"));
    expect(broken).toMatchObject({ compatibility: "none", problems: [{ line: 7 }] });
    // The editor gets it anyway.
    expect(broken.preset).not.toBeNull();
    expect(importShadertoy(`${TOY}// ${"x".repeat(70_000)}`)).toMatchObject({ preset: null, compatibility: "none" });
  });
});

describe("an ISF shader", () => {
  it("comes in with its controls and goes out as it was", () => {
    const result = importIsf(ISF, { name: "Dots" });
    expect(result).toMatchObject({ problems: [], changes: [] });
    const { preset } = result;
    expect(preset?.meta).toMatchObject({ name: "Dots", author: "Somebody Else", license: "MIT", description: "Dots from the bass", tags: ["isf", "imported", "generator", "audio"] });
    expect(preset?.controls.map((c) => [c.label, c.type, c.default])).toEqual([["size", "number", 0.25], ["spot, sideways", "number", 0.5], ["spot, up and down", "number", 0.5], ["tone", "color", "#ff8000"], ["inputImage", "image", "artwork"]]);
    expect(exportIsf(preset!)).toBe(ISF);
    expect(exportShadertoy(preset!)).toBeNull();
  });
  it("needs its description", () => {
    expect(importIsf("void main() {}")).toMatchObject({ preset: null, compatibility: "none" });
  });
});

describe("what a text says about itself", () => {
  it.each([
    ["// Created by inigo - iq/2013\n// License Creative Commons Attribution-NonCommercial-ShareAlike 3.0", "inigo", "CC-BY-NC-SA-3.0"],
    ["/*\n * Author: Jo Li\n * This work is licensed under a Creative Commons Attribution-ShareAlike 4.0 International License.\n */", "Jo Li", "CC-BY-SA-4.0"],
    ["// Copyright (c) 2019 Kim, 2020\n// The MIT License", "Kim", "MIT"],
    ["void main() {} // by the way", "", ""],
  ])("%s", (text, author, license) => {
    expect(creditsOf(text)).toEqual({ author, license });
  });
});

describe("on a stage", () => {
  let canvases: ReturnType<typeof fakeCanvases> | null = null;
  afterEach(() => canvases?.restore());

  it.each([
    ["Shadertoy", () => importShadertoy(TOY.replace("iChannel2", "iChannel1"), { channels: { 3: "noise" } }).preset],
    ["Shadertoy with tabs", () => importShadertoy(TOY, { tabs: [{ name: "A", code: TOY }], channels: { 2: "pass:A" } }).preset],
    ["ISF", () => importIsf(ISF).preset],
  ])("%s runs and leaves nothing behind", async (_, make) => {
    canvases = fakeCanvases();
    const bench = new StageBench({ backend: "webgl2" });
    const artwork = Object.assign(document.createElement("canvas"), { width: 300, height: 300 });
    bench.stage.setMedia({ artwork });
    const result = await bench.stage.show(make(), { deliberate: true });
    expect(result.shown).toBe(true);
    expect(result.problems).toEqual([]);
    bench.frames(60);
    bench.resize(300, 500);
    bench.frames(40);
    expect(bench.stage.status.problems).toEqual([]);
    const [gl] = canvases.gl;
    expect(gl.draws).toBeGreaterThan(200);
    bench.stage.dispose();
    expect([...gl.alive]).toEqual([]);
  });
});
