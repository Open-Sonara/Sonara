import { passEffect } from "../../render/effect-pass";
import type { PARAMS } from "./spec";

/** Pixels a line needs, so its glow and the gap between two lines can be seen. */
const LINE = 3;

export const { create } = passEffect<typeof PARAMS>({
  fragment: `
/** One line of the tube: the picture there, soft sideways, with colors softer than brightness (as over an antenna). */
vec3 row(float x, float line, float rows) {
  float y = (line + 0.5) / rows;
  float w = u_bleed * 0.0035;
  vec3 a = source(vec2(x - w, y)).rgb, b = source(vec2(x, y)).rgb, c = source(vec2(x + w, y)).rgb;
  vec3 sharp = (a + b * 2.0 + c) * 0.25;
  vec3 wide = (a + c + source(vec2(x - w * 3.0, y)).rgb + source(vec2(x - w * 5.0, y)).rgb) * 0.25;
  float k = min(1.0, u_bleed * 1.4);
  return max(mix(sharp, luma(sharp) + wide - luma(wide), k), 0.0);
}
vec4 draw(vec2 uv) {
  vec2 p = uv * 2.0 - 1.0;
  p *= 1.0 + u_curve * vec2(0.1, 0.13) * p.yx * p.yx;
  vec2 at = p * 0.5 + 0.5;

  float rows = floor(min(u_rows, uResolution.y / ${LINE}.0));
  float y = at.y * rows, line = floor(y - 0.5);
  vec3 c = vec3(0.0);
  // The two nearest lines. Bright ones are wider, as a strong beam is.
  for (int i = 0; i < 2; i++) {
    float n = line + float(i);
    vec3 s = row(at.x, n, rows);
    vec3 width = mix(vec3(0.24), vec3(0.42), sqrt(min(s, 1.0)));
    float d = y - n - 0.5;
    vec3 beam = exp(-d * d / (2.0 * width * width)) * 0.3989 / width;
    float plain = max(1.0 - abs(d), 0.0);
    c += s * mix(vec3(plain), beam, u_lines);
  }

  // Stripes of red, green and blue, one screen pixel each (more on fine screens).
  float stripe = mod(floor(gl_FragCoord.x / max(1.0, floor(uPixelRatio + 0.5))), 3.0);
  vec3 mask = vec3(stripe == 0.0, stripe == 1.0, stripe == 2.0);
  c *= mix(vec3(1.0), 0.55 + mask * 1.35, u_mask);

  float aspect = uResolution.x / uResolution.y;
  vec2 q = abs(p) * vec2(aspect, 1.0) - vec2(aspect, 1.0) + 0.09 * (0.3 + u_curve);
  float corner = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - 0.09 * (0.3 + u_curve);
  float inside = u_curve > 0.0 || u_edges > 0.0 ? clamp(0.5 - corner * uResolution.y * 0.4, 0.0, 1.0) : 1.0;
  float shade = 1.0 - u_edges * 0.75 * smoothstep(0.35, 1.5, length(p * vec2(0.92, 1.0)));
  return vec4(c * inside * shade, source(uv).a);
}`,
  flat(to, source, { width, height, ratio }, { params, scratch }) {
    const curve = params.num("curve");
    const lines = params.num("lines");
    const bleed = params.num("bleed");
    const mask = params.num("mask");
    const edges = params.num("edges");
    const corner = height * 0.045 * (0.3 + curve);
    to.save();
    if (curve > 0 || edges > 0) {
      // No curved glass here: only its corners.
      to.fillStyle = "#000";
      to.fillRect(0, 0, width, height);
      to.beginPath();
      to.roundRect(0, 0, width, height, corner);
      to.clip();
    }
    to.drawImage(source, 0, 0);
    if (bleed > 0) {
      to.globalAlpha = 0.4 * bleed;
      to.drawImage(source, bleed * 0.0035 * width, 0);
      to.drawImage(source, -bleed * 0.0035 * width, 0);
      to.globalAlpha = 1;
    }
    // What lines and stripes take away.
    to.globalCompositeOperation = "lighter";
    to.globalAlpha = Math.min(1, lines * 0.4 + mask * 0.45);
    to.drawImage(source, 0, 0);
    to.globalAlpha = 1;
    const line = Math.max(LINE, Math.round(height / params.num("rows")));
    const dot = Math.max(1, Math.round(ratio));
    const tile = scratch.get(0, dot * 3, line);
    const dim = Math.round(255 * (1 - mask * 0.4));
    ["#f00", "#0f0", "#00f"].forEach((_, i) => {
      tile.fillStyle = `rgb(${[0, 1, 2].map((k) => (k === i ? 255 : dim)).join(",")})`;
      tile.fillRect(i * dot, 0, dot, line);
    });
    for (let y = 0; y < line; y += 1) {
      const d = ((y + 0.5) / line - 0.5) * 2;
      tile.fillStyle = `rgba(0,0,0,${lines * 0.75 * d * d})`;
      tile.fillRect(0, y, dot * 3, 1);
    }
    const pattern = to.createPattern(tile.canvas, "repeat");
    to.globalCompositeOperation = "multiply";
    if (pattern) {
      to.fillStyle = pattern;
      to.fillRect(0, 0, width, height);
    }
    if (edges > 0) {
      to.globalCompositeOperation = "source-atop";
      to.translate(width / 2, height / 2);
      to.scale(width / 2, height / 2);
      const shade = to.createRadialGradient(0, 0, 0.35, 0, 0, 1.5);
      for (let i = 0; i <= 4; i += 1) shade.addColorStop(i / 4, `rgba(0,0,0,${edges * 0.75 * (i / 4) ** 2 * (3 - i / 2)})`);
      to.fillStyle = shade;
      to.fillRect(-1, -1, 2, 2);
    }
    to.restore();
    to.globalCompositeOperation = "destination-in";
    to.drawImage(source, 0, 0);
  },
});
