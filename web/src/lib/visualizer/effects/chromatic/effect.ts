import { passEffect } from "../../render/effect-pass";
import type { PARAMS } from "./spec";

/** Of the picture's height, at the edge. */
const MOST = 0.045;

export const { create } = passEffect<typeof PARAMS>({
  active: (params) => params.num("amount") > 0.001,
  fragment: `
vec4 draw(vec2 uv) {
  vec2 p = uv * 2.0 - 1.0;
  vec2 shape = vec2(uResolution.y / uResolution.x, 1.0);
  vec2 away = u_direction == 0 ? p * dot(p, p) * 0.5 : vec2(1.0, 0.0);
  away *= shape * u_amount * u_amount * ${MOST.toFixed(4)};
  // Seven steps from red to blue instead of three copies: a wide shift looks like a rainbow, not like a misprint.
  vec4 sum = vec4(0.0);
  vec3 weights = vec3(0.0);
  float alpha = 0.0;
  for (int i = 0; i < 7; i++) {
    float t = float(i) / 3.0 - 1.0;
    vec3 w = max(vec3(-t, 1.0 - abs(t) * 1.4, t), 0.0);
    vec4 c = sourceMirrored(uv + away * t);
    sum.rgb += c.rgb * w;
    alpha = max(alpha, c.a);
    weights += w;
  }
  return vec4(sum.rgb / weights, alpha);
}`,
  flat(to, source, { width, height }, { params, scratch }) {
    const shift = (params.num("amount") ** 2 * MOST * height) / 2;
    const sideways = params.str("direction") === "sideways";
    const colors = ["#ff0000", "#00ff00", "#0000ff"];
    to.globalCompositeOperation = "lighter";
    for (let i = 0; i < 3; i += 1) {
      const part = scratch.get(0, width, height);
      // All three a little larger than the picture, so none leaves a gap at the edge.
      const x = sideways ? -shift * i : -shift * (2 - i) * 0.7;
      const y = sideways ? 0 : (x * height) / width;
      const w = width + (sideways ? shift * 2 : -x * 2);
      part.drawImage(source, x, y, w, height - y * 2);
      part.globalCompositeOperation = "multiply";
      part.fillStyle = colors[i];
      part.fillRect(0, 0, width, height);
      // "multiply" also fills what is transparent.
      part.globalCompositeOperation = "destination-in";
      part.drawImage(source, x, y, w, height - y * 2);
      to.drawImage(part.canvas, 0, 0);
    }
  },
});
