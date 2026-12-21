import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { code, color, gradient, image, number } from "../../scene/schema";
import { STARTER } from "./starter";

const value = <K extends string>(key: K, at: number, start = 0.5) => number(key, `Value ${at}`, start, 0, 1, { flash: 0.3, ...(at > 4 ? { advanced: true } : {}) });

/** What code of one's own can be fed with. It names and ranges them itself (declare.ts); in the document they are 0–1. */
export const PARAMS = [
  code("code", "Code", STARTER, { language: "glsl" }),
  number("speed", "Speed", 1, 0, 3, { unit: "×" }),
  value("p1", 1),
  value("p2", 2),
  value("p3", 3),
  value("p4", 4),
  value("p5", 5, 0),
  value("p6", 6, 0),
  value("p7", 7, 0),
  value("p8", 8, 0),
  value("p9", 9, 0),
  value("p10", 10, 0),
  value("p11", 11, 0),
  value("p12", 12, 0),
  color("color_a", "Color A", "palette:0"),
  color("color_b", "Color B", "palette:1"),
  color("color_c", "Color C", "palette:2", { advanced: true }),
  color("color_d", "Color D", "palette:text", { advanced: true }),
  gradient("colors", "Colors", ["palette:bg", "palette:0", "palette:1", "palette:2"]),
  image("image", "Image", "", { advanced: true }),
  image("image_b", "Image B", "", { advanced: true }),
] as const;

export const shader: LayerEntry = {
  spec: {
    type: "shader",
    label: "Shader",
    help: "A picture written as GLSL code",
    group: "shader",
    backends: ["webgl2"],
    // Nobody can tell what code does; authors say it in the preset. That it moves at all is all one can assume.
    flashing: "none",
    motion: "low",
    cost: 30,
    coverage: 1,
    params: PARAMS,
    rebuild: ["code"],
  } satisfies LayerSpec<typeof PARAMS>,
  needs: (params) => {
    // Reading the code is enough: names that don't occur can't be used. iChannel: Shadertoy, "audio…": ISF inputs.
    const has = (pattern: RegExp) => pattern.test(String(params.code));
    const foreign = has(/iChannel\d|"audio(FFT)?"/);
    return {
      levels: true,
      tempo: has(/uBeat|uOnset|uBpm|uFlux|uPulse|"event"/),
      spectrum: foreign || has(/spectrum|uAudio|uBands|\bband\(/),
      waveform: foreign || has(/\bwave|uAudio/),
      stereo: has(/LR\(|uBalance|uWidth|"audio(FFT)?"/),
    };
  },
  load: () => import("./layer"),
};
