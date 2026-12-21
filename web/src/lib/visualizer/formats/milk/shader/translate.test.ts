import { describe, expect, it } from "vitest";
import { CONVERTED } from "../../__fixtures__/converted";
import { MILK } from "../../__fixtures__/milk";
import { readPreset } from "../read";
import { parseShader } from "./syntax";
import { shaderTokens, ShaderTextError } from "./tokens";
import { translateShader } from "./translate";

const hlsl = (text: string, kind: "warp" | "comp" = "comp") => translateShader(text, { dialect: "hlsl", kind });
/** The shader's own function, without what every translation has. */
const body = (glsl: string) => /void shader\(\) \{\n([\s\S]*?)\n\}\nvoid main/.exec(glsl)?.[1] ?? "";
const fails = (text: string, kind: "warp" | "comp" = "comp"): ShaderTextError => {
  try {
    hlsl(text, kind);
  } catch (error) {
    if (error instanceof ShaderTextError) return error;
    throw error;
  }
  throw new Error("It was translated");
};

describe("the shader translator", () => {
  it("translates every shader of the test presets", () => {
    for (const text of [...Object.values(MILK), ...Object.values(CONVERTED)]) {
      const { preset } = readPreset(text);
      for (const kind of ["warp", "comp"] as const) {
        const shader = preset?.[kind] ?? "";
        if (!shader.trim() || /missing_value|\* ;/.test(shader)) continue;
        const { glsl } = translateShader(shader, { dialect: preset!.language, kind });
        expect(glsl).toContain("void main()");
        expect(glsl).not.toMatch(/\btex2D|\bfloat[234]\b|\blerp\(|\bfrac\(|\bsaturate\(/);
      }
    }
  });

  it("turns HLSL's words into GLSL's", () => {
    const { glsl, textures } = hlsl("shader_body { float3 a = lerp(tex2D(sampler_main, uv).xyz, float3(1, 0, 0), 0.5); ret = saturate(frac(a * 2)); }");
    expect(body(glsl)).toBe("vec3 v1_a = mix(textureLod(uTexture0, uv, 0.0).xyz, vec3(1.0, 0.0, 0.0), vec3(0.5));\n(ret = clamp(fract((v1_a * 2.0)), 0.0, 1.0));");
    expect(textures).toEqual([{ texture: "main", linear: true, repeat: true, dim: 2, uniform: "uTexture0" }]);
  });

  it("keeps HLSL's order of matrices: rows become columns, and mul turns round", () => {
    const { glsl } = hlsl("shader_body { float2x2 m = float2x2(1, 2, 3, 4); float2 p = mul(uv, m); float2 q = mul(m, uv); ret = float3(p + q + m[1], m._m01); }");
    const code = body(glsl);
    expect(code).toContain("mat2x2 v1_m = mat2x2(1.0, 2.0, 3.0, 4.0);");
    expect(code).toContain("vec2 v2_p = (v1_m * uv);");
    expect(code).toContain("vec2 v3_q = (uv * v1_m);");
    expect(code).toContain("v1_m[1]");
    expect(code).toContain("v1_m[0][1]");
  });

  it("reads MilkDrop's names: blurred copies with their range, sizes, rotations, noise and files", () => {
    const { glsl, textures, sizes, rotations, files } = hlsl(
      "sampler sampler_clouds; shader_body { float3x3 m = (float3x3)rot_s1; ret = mul(float3(uv, 1), m) + GetBlur2(uv) + tex3D(sampler_noisevol_lq, float3(uv, time)).xyz + tex2D(sampler_fc_clouds, uv * texsize_clouds.xy).xyz; }",
    );
    expect(rotations).toBe(true);
    expect(files).toEqual(["clouds"]);
    expect(sizes).toEqual(["clouds"]);
    expect(textures.map((t) => [t.texture, t.dim, t.linear, t.repeat])).toEqual([
      ["blur2", 2, true, true],
      ["noisevol_lq", 3, true, true],
      ["clouds", 2, true, false],
    ]);
    // A blurred copy holds a part of the range, given in uMilk[11].
    expect(glsl).toContain("(uMilk[11].w - uMilk[11].z) + uMilk[11].z");
  });

  it("bounds every loop: all of them together take at most 1024 rounds", () => {
    const code = body(hlsl("shader_body { for (int i = 0; i < 5000; i++) ret += 0.001; while (true) { ret += 1; } }").glsl);
    expect(code.match(/if \(\+\+rounds > 1024\) break;/g)).toHaveLength(2);
  });

  it("divides as MilkDrop's graphics cards did: by 0 gives a large number, and 0 times that is 0", () => {
    const code = body(hlsl("shader_body { ret = 1 / (uv.x - 0.5) * 0 + 1/3 + uv.y / 2; }").glsl);
    expect(code).toContain("(1.0 * sInv((uv.x - 0.5)))");
    expect(code).toContain("(1.0 / 3.0)");
    expect(code).toContain("(uv.y / 2.0)");
  });

  it("takes macros, constants and functions of the preset's own", () => {
    const { glsl } = hlsl("#define TWO 2\nstatic const float share = 0.5;\nfloat3 twice(float3 c) { return c * TWO; }\nshader_body { ret = twice(GetPixel(uv)) * share; }", "warp");
    expect(glsl).toContain("vec3 f_twice(vec3 v2_c)");
    expect(body(glsl)).toContain("(ret = (f_twice(textureLod(uTexture0, uv, 0.0).xyz) * v1_share));");
  });

  it("says what isn't possible, with the line", () => {
    expect(fails("shader_body {\n  ret = nothing;\n}")).toMatchObject({ message: "There is no “nothing”", line: 2 });
    expect(fails("shader_body { ret = tex2D(sampler_main); }").message).toBe("tex2D() needs a picture and a place");
    expect(fails("float f(float x) { return f(x); }\nshader_body { ret = f(1); }").message).toBe("f() calls itself");
    expect(fails("shader_body {\n ret = 1 +;\n}").line).toBe(2);
    const pictures = Array.from({ length: 12 }, (_, i) => `tex2D(sampler_file${i}, uv).x`).join(" + ");
    expect(fails(`shader_body { ret = ${pictures}; }`).message).toBe("It reads 12 different pictures; 11 are possible");
    // A function used many times is written out each time: that has a limit too.
    const deep = Array.from({ length: 12 }, (_, i) => `float f${i + 1}(float x) { return f${i}(x) + f${i}(x * 2); }`).join("\n");
    expect(fails(`float f0(float x) { return sin(x) * cos(x) + tan(x) * x + x * x * x; }\n${deep}\nshader_body { ret = f12(uv.x); }`).message).toBe("The shader is too long when its functions are written out");
  });

  it("has a limit for text that would take long to read", () => {
    expect(() => shaderTokens("x ".repeat(70_000))).toThrow(ShaderTextError);
    expect(() => parseShader(`shader_body { ret = ${"(".repeat(2000)}1${")".repeat(2000)}; }`, "hlsl")).toThrow(ShaderTextError);
  });

  it("reads the GLSL of the converted packs, with their matrix order", () => {
    const preset = readPreset(CONVERTED.glsl).preset!;
    const warp = translateShader(preset.warp, { dialect: "glsl", kind: "warp" });
    // A converted warp shader leaves the decay to the shader that runs it.
    expect(warp.glsl).toContain("ret * uMilk[12].z");
    const comp = body(translateShader(preset.comp, { dialect: "glsl", kind: "comp" }).glsl);
    expect(comp).toContain("(v1_p_1 = (v2_m_2 * v1_p_1));");
  });
});
