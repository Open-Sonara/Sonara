import type { TransitionModule } from "../render/types";
import { scratch } from "./flat";

const SOFT = 0.08;

/** A soft edge from the lower left to the upper right. */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) {
  float aspect = uResolution.x / uResolution.y;
  float s = (uv.x * aspect + uv.y) / (aspect + 1.0);
  return mix(from(uv), to(uv), 1.0 - smoothstep(t * (1.0 + ${SOFT}) - ${SOFT}, t * (1.0 + ${SOFT}), s));
}
`,
  draw2d(ctx, from, to, t, { width, height }) {
    ctx.drawImage(from, 0, 0, width, height);
    const top = scratch(8, width, height);
    if (!top) return;
    top.drawImage(to, 0, 0, width, height);
    // s = (x + height − y) / (width + height), as in the shader: 0 in the lower left corner, 1 in the upper right one.
    const half = (width + height) / 2;
    const fade = top.createLinearGradient(0, height, half, height - half);
    const end = t * (1 + SOFT);
    const alpha = (s: number) => Math.max(0, Math.min(1, (end - s) / SOFT));
    const stops = [0, end - SOFT, end, 1].map((s) => Math.max(0, Math.min(1, s)));
    for (const s of stops) fade.addColorStop(s, `rgba(0,0,0,${alpha(s)})`);
    top.globalCompositeOperation = "destination-in";
    top.fillStyle = fade;
    top.fillRect(0, 0, width, height);
    ctx.drawImage(top.canvas, 0, 0, width, height);
  },
};
