import type { TransitionModule } from "../render/types";

/** One picture fades into the other. Also what every other transition becomes with reduced motion. */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) { return mix(from(uv), to(uv), t); }
`,
  draw2d(ctx, from, to, t, size) {
    ctx.drawImage(from, 0, 0, size.width, size.height);
    // "lighter" with both weighted adds up to exactly the mix, also where the pictures are transparent.
    ctx.globalCompositeOperation = "destination-in";
    ctx.fillStyle = `rgba(0,0,0,${1 - t})`;
    ctx.fillRect(0, 0, size.width, size.height);
    ctx.globalCompositeOperation = "lighter";
    ctx.globalAlpha = t;
    ctx.drawImage(to, 0, 0, size.width, size.height);
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
  },
};
