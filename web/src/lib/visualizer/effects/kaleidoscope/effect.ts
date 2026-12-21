import { passEffect } from "../../render/effect-pass";
import type { PARAMS } from "./spec";

export const { create } = passEffect<typeof PARAMS>({
  fragment: `
vec4 draw(vec2 uv) {
  vec2 p = centered(uv);
  float slice = PI / u_segments;
  float turn = (u_angle + uPhase / 60.0) * TAU;
  float a = atan(p.y, p.x) + PI * 0.5;
  a = abs(mod(a, 2.0 * slice) - slice);
  // The slice stands still on the screen; what it shows turns.
  vec2 q = length(p) * vec2(cos(a + turn), sin(a + turn)) / u_zoom + vec2(u_x, u_y);
  return sourceMirrored(q * vec2(uResolution.y / uResolution.x, 1.0) * 0.5 + 0.5);
}`,
  flat(to, source, { width, height }, { params, phase }) {
    const segments = params.num("segments");
    const slice = Math.PI / segments;
    const turn = (params.num("angle") + phase / 60) * Math.PI * 2;
    const zoom = params.num("zoom");
    const reach = Math.hypot(width, height) / 2 + 2;
    const pattern = to.createPattern(source, "repeat");
    if (!pattern) return;
    to.fillStyle = pattern;
    to.translate(width / 2, height / 2);
    for (let i = 0; i < segments * 2; i += 1) {
      to.save();
      to.rotate(Math.PI / 2 + i * slice);
      if (i % 2) {
        to.scale(1, -1);
        to.rotate(-slice);
      }
      to.beginPath();
      to.moveTo(0, 0);
      // A little wider than the slice, or the background shines through between two of them.
      to.arc(0, 0, reach, -0.004, slice + 0.004);
      to.clip();
      to.rotate(turn);
      to.scale(zoom, zoom);
      to.translate(-(width / 2 + (params.num("x") * height) / 2), -(height / 2 - (params.num("y") * height) / 2));
      to.fillRect(-width * 4, -height * 4, width * 9, height * 9);
      to.restore();
    }
  },
});
