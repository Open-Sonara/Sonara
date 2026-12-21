import { shaderLayer } from "../../render/gl/shader-layer";
import type { PARAMS } from "./spec";

export const { create } = shaderLayer<typeof PARAMS>({
  fragment: (env) => env.params.str("code"),
  target: (quality) => ({ scale: quality.shaderSteps < 0.5 ? 0.6 : quality.shaderSteps < 0.8 ? 0.8 : 1 }),
});
