import { passEffect } from "../../render/effect-pass";
import type { PARAMS } from "./spec";

export const { create } = passEffect<typeof PARAMS>({
  fragment: `
vec4 draw(vec2 uv) {
  vec2 p = uv - 0.5;
  if (u_mode == 0) p.x = -abs(p.x);
  else if (u_mode == 1) p.x = abs(p.x);
  else if (u_mode == 2) p.y = abs(p.y);
  else if (u_mode == 3) p.y = -abs(p.y);
  else p = -abs(p) * vec2(1.0, -1.0);
  vec2 shift = u_mode == 2 || u_mode == 3 ? vec2(0.0, u_shift) : vec2(u_shift, 0.0);
  return sourceMirrored(p + 0.5 - shift);
}`,
  flat(to, source, { width, height }, { params }) {
    const mode = params.str("mode");
    const shift = params.num("shift");
    const upright = mode === "top" || mode === "bottom";
    // One half as it is, then the same drawn the other way round into the other half.
    const half = (flipX: boolean, flipY: boolean, x: number, y: number, w: number, h: number) => {
      to.save();
      to.beginPath();
      to.rect(x, y, w, h);
      to.clip();
      if (flipX) {
        to.translate(width, 0);
        to.scale(-1, 1);
      }
      if (flipY) {
        to.translate(0, height);
        to.scale(1, -1);
      }
      to.drawImage(source, upright ? 0 : shift * width, upright ? -shift * height : 0);
      to.restore();
    };
    const [w, h] = [width / 2, height / 2];
    if (mode === "left" || mode === "right") {
      half(mode === "right", false, 0, 0, w, height);
      half(mode === "left", false, w, 0, w, height);
    } else if (upright) {
      half(false, mode === "bottom", 0, 0, width, h);
      half(false, mode === "top", 0, h, width, h);
    } else for (const x of [0, 1]) for (const y of [0, 1]) half(x === 1, y === 1, x * w, y * h, w, h);
  },
});
