import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { code, color, gradient, image, number } from "../../scene/schema";
import { STARTER } from "./starter";

/** What code of one's own can be fed with: its uniforms are u_p1 … u_p8, u_color_a, u_color_b, u_colors, u_image. */
export const PARAMS = [
  code("code", "Code", STARTER, { language: "glsl" }),
  number("speed", "Speed", 1, 0, 3, { unit: "×" }),
  number("p1", "Value 1", 0.5, 0, 1, { flash: 0.3 }),
  number("p2", "Value 2", 0.5, 0, 1, { flash: 0.3 }),
  number("p3", "Value 3", 0.5, 0, 1, { flash: 0.3 }),
  number("p4", "Value 4", 0.5, 0, 1, { flash: 0.3 }),
  number("p5", "Value 5", 0, 0, 1, { flash: 0.3, advanced: true }),
  number("p6", "Value 6", 0, 0, 1, { flash: 0.3, advanced: true }),
  number("p7", "Value 7", 0, 0, 1, { flash: 0.3, advanced: true }),
  number("p8", "Value 8", 0, 0, 1, { flash: 0.3, advanced: true }),
  color("color_a", "Color A", "palette:0"),
  color("color_b", "Color B", "palette:1"),
  gradient("colors", "Colors", ["palette:bg", "palette:0", "palette:1", "palette:2"]),
  image("image", "Image", "", { advanced: true }),
] as const;

export const shader: LayerEntry = {
  spec: {
    type: "shader",
    label: "Shader",
    help: "A picture written as GLSL code",
    group: "shader",
    backends: ["webgl2"],
    // Nobody can tell what code does; authors say it in the preset.
    flashing: "none",
    motion: "medium",
    cost: 30,
    coverage: 1,
    params: PARAMS,
    rebuild: ["code"],
  } satisfies LayerSpec<typeof PARAMS>,
  needs: (params) => {
    const text = String(params.code);
    // Reading the code is enough: names that don't occur can't be used.
    return {
      levels: true,
      tempo: /uBeat|uOnset|uBpm|uFlux|uPulse/.test(text),
      spectrum: /spectrum|uAudio/.test(text),
      waveform: /\bwave|uAudio/.test(text),
      stereo: /LR\(|uBalance|uWidth/.test(text),
    };
  },
  load: () => import("./layer"),
};
