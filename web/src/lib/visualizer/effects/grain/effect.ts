import { passEffect } from "../../render/effect-pass";
import type { PARAMS } from "./spec";

/** New grain 24 times a second, as film has. */
const RATE = 24;
const TILE = 128;

function tile(ctx: CanvasRenderingContext2D): void {
  const image = ctx.createImageData(TILE, TILE);
  let seed = 7;
  for (let i = 0; i < image.data.length; i += 4) {
    seed = (seed * 48_271) % 2_147_483_647;
    image.data[i] = image.data[i + 1] = image.data[i + 2] = seed & 255;
    image.data[i + 3] = 255;
  }
  ctx.putImageData(image, 0, 0);
}
let noise: HTMLCanvasElement | null = null;

export const { create } = passEffect<typeof PARAMS>({
  active: (params) => params.num("amount") > 0.001,
  fragment: `
float at(ivec2 p) { return texelFetch(uNoise, p & 63, 0).r; }
vec4 draw(vec2 uv) {
  vec4 s = source(uv);
  vec2 p = gl_FragCoord.xy / max(1.0, u_size * uPixelRatio) + floor(hash2(vec2(floor(uTime * ${RATE}.0), 3.0)) * 64.0);
  ivec2 i = ivec2(floor(p));
  vec2 f = u_size > 1.05 ? smoothstep(0.0, 1.0, fract(p)) : vec2(0.0);
  float n = mix(mix(at(i), at(i + ivec2(1, 0)), f.x), mix(at(i + ivec2(0, 1)), at(i + ivec2(1, 1)), f.x), f.y) - 0.5;
  // Most in the middle tones: black stays clean and light areas don't get dirty.
  float l = clamp(luma(s.rgb), 0.0, 1.0);
  float k = u_amount * (0.05 + 0.75 * sqrt(l) * (1.0 - 0.6 * l));
  return vec4(max(s.rgb + n * k * 0.45 * s.a, 0.0), s.a);
}`,
  flat(to, source, { width, height, ratio }, { params, ctx }) {
    to.drawImage(source, 0, 0);
    if (!noise) {
      noise = Object.assign(document.createElement("canvas"), { width: TILE, height: TILE });
      const own = noise.getContext("2d");
      if (own) tile(own);
    }
    const pattern = to.createPattern(noise, "repeat");
    if (!pattern) return;
    const scale = Math.max(1, params.num("size") * ratio);
    const step = Math.floor(ctx.time * RATE);
    to.globalCompositeOperation = "overlay";
    to.globalAlpha = Math.min(1, params.num("amount") * 0.5);
    to.scale(scale, scale);
    to.translate(-((step * 53) % TILE), -((step * 97) % TILE));
    to.fillStyle = pattern;
    to.fillRect(0, 0, width / scale + TILE, height / scale + TILE);
    to.setTransform(1, 0, 0, 1, 0, 0);
    to.globalAlpha = 1;
    to.globalCompositeOperation = "destination-in";
    to.drawImage(source, 0, 0);
  },
});
