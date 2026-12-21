import type { TransitionModule } from "../render/types";

/** Rounded corners, of the cover's shorter side. */
const ROUND = 0.06;

/**
 * The cover comes up in the middle, grows until it fills the screen, and the next preset appears in it. Without a
 * cover the next preset grows out of the middle.
 */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) {
  vec4 a = from(uv), b = to(uv);
  float aspect = uResolution.x / uResolution.y;
  vec2 p = centered(uv);
  if (uHasArtwork < 0.5) {
    float g = smoothstep(0.0, 1.0, t);
    vec2 q = (uv - 0.5) / mix(0.55, 1.0, g) + 0.5;
    vec2 inside = step(vec2(0.0), q) * step(q, vec2(1.0));
    return mix(a, to(q) * inside.x * inside.y, g);
  }
  vec2 shape = vec2(uArtworkAspect, 1.0) / max(uArtworkAspect, 1.0);
  // Half the cover's size: from a third of the height to more than the screen's corners.
  float grow = smoothstep(0.0, 0.7, t);
  float size = mix(0.36, length(vec2(aspect, 1.0)) * 1.08 / min(shape.x, shape.y), grow * grow);
  vec2 box = size * shape;
  vec2 q = p / box;
  float r = ${ROUND} * 2.0;
  vec2 d = abs(q) - 1.0 + r;
  float dist = (length(max(d, 0.0)) + min(max(d.x, d.y), 0.0) - r) * min(box.x, box.y);
  float inside = clamp(0.5 - dist * uResolution.y * 0.5, 0.0, 1.0);
  float appear = smoothstep(0.0, 0.18, t);
  vec4 cover = artwork(clamp(q * 0.5 + 0.5, 0.0, 1.0));
  cover = vec4(cover.rgb / max(cover.a, 1e-3), 1.0);
  float shadow = (1.0 - smoothstep(0.0, 0.18, dist)) * 0.45 * appear * (1.0 - grow);
  vec4 under = vec4(a.rgb * (1.0 - shadow), a.a);
  vec4 top = mix(cover, b, smoothstep(0.45, 1.0, t));
  return mix(under, top, inside * appear);
}
`,
  draw2d(ctx, from, to, t, { width, height }, { artwork }) {
    const ease = (x: number) => (x <= 0 ? 0 : x >= 1 ? 1 : x * x * (3 - 2 * x));
    if (!artwork) {
      const g = ease(t);
      ctx.drawImage(from, 0, 0, width, height);
      const k = 0.55 + 0.45 * g;
      ctx.globalAlpha = g;
      ctx.drawImage(to, (width * (1 - k)) / 2, (height * (1 - k)) / 2, width * k, height * k);
      ctx.globalAlpha = 1;
      return;
    }
    const aspect = artwork.width / artwork.height || 1;
    const [sx, sy] = aspect >= 1 ? [1, 1 / aspect] : [aspect, 1];
    const grow = ease(t / 0.7);
    const size = 0.36 + ((Math.hypot(width / height, 1) * 1.08) / Math.min(sx, sy) - 0.36) * grow * grow;
    const w = size * sx * height;
    const h = size * sy * height;
    const appear = ease(t / 0.18);
    ctx.drawImage(from, 0, 0, width, height);
    ctx.save();
    ctx.globalAlpha = appear;
    ctx.beginPath();
    ctx.roundRect(width / 2 - w, height / 2 - h, w * 2, h * 2, Math.min(w, h) * ROUND * 2);
    ctx.shadowColor = `rgba(0,0,0,${0.45 * (1 - grow)})`;
    ctx.shadowBlur = height * 0.04;
    ctx.fillStyle = "#000";
    ctx.fill();
    ctx.shadowColor = "transparent";
    ctx.clip();
    ctx.drawImage(artwork, width / 2 - w, height / 2 - h, w * 2, h * 2);
    ctx.globalAlpha = appear * ease((t - 0.45) / 0.55);
    ctx.drawImage(to, 0, 0, width, height);
    ctx.restore();
    ctx.globalAlpha = 1;
  },
};
