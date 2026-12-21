import { passEffect } from "../../render/effect-pass";
import { toCss } from "../../scene/color";
import type { PARAMS } from "./spec";

export const { create } = passEffect<typeof PARAMS>({
  active: (params) => params.num("amount") > 0.001,
  fragment: `
vec4 draw(vec2 uv) {
  vec4 s = source(uv);
  vec2 p = uv * 2.0 - 1.0;
  float aspect = uResolution.x / uResolution.y;
  vec2 q = p * mix(vec2(1.0), vec2(max(aspect, 1.0), max(1.0 / aspect, 1.0)) * 0.8, u_round);
  float d = length(q) / 1.4142;
  float k = smoothstep(u_size * 0.9, 1.05, d) * u_amount * u_color.a;
  return vec4(mix(s.rgb, u_color.rgb * s.a, k), s.a);
}`,
  flat(to, source, { width, height }, { params }) {
    to.drawImage(source, 0, 0);
    const fade = to.createRadialGradient(0, 0, 0, 0, 0, 1);
    const color = params.color("color");
    const amount = params.num("amount");
    const from = Math.min(0.99, params.num("size") * 0.9);
    for (let i = 0; i <= 6; i += 1) {
      const x = i / 6;
      fade.addColorStop(Math.min(1, from + (1 - from) * x), toCss(color, x * x * (3 - 2 * x) * amount));
    }
    const round = params.num("round");
    const aspect = width / height;
    to.globalCompositeOperation = "source-atop";
    to.translate(width / 2, height / 2);
    const reach = 1.4142 / 2;
    to.scale((width * reach) / (1 + (Math.max(aspect, 1) * 0.8 - 1) * round), (height * reach) / (1 + (Math.max(1 / aspect, 1) * 0.8 - 1) * round));
    to.fillStyle = fade;
    to.fillRect(-3, -3, 6, 6);
  },
});
