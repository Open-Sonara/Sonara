import type { TransitionModule } from "../render/types";

/** Darker until black, then the new picture comes up. Only the colors fade: a transparent picture stays as it is. */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) {
  vec4 a = from(uv), b = to(uv);
  float out_ = smoothstep(0.0, 0.5, t), in_ = smoothstep(0.5, 1.0, t);
  return vec4(mix(a.rgb * (1.0 - out_), b.rgb, in_), mix(a.a, b.a, in_));
}
`,
  draw2d(ctx, from, to, t, { width, height }) {
    const half = t < 0.5;
    const k = half ? t * 2 : t * 2 - 1;
    ctx.drawImage(half ? from : to, 0, 0, width, height);
    ctx.globalCompositeOperation = "source-atop";
    ctx.fillStyle = `rgba(0,0,0,${half ? k * k * (3 - 2 * k) : 1 - k * k * (3 - 2 * k)})`;
    ctx.fillRect(0, 0, width, height);
    ctx.globalCompositeOperation = "source-over";
  },
};
