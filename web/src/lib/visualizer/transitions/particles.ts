import type { TransitionModule } from "../render/types";

const ROWS = 24;
/** Canvas 2D clips with one path: fewer, larger pieces. */
const ROWS_2D = 16;
/** The last piece starts this late (of the whole time). */
const LATE = 0.55;

/**
 * The old picture comes apart into round pieces that rise and shrink, from left to right, and the new one is under it.
 * Each piece carries its part of the picture along; dark ones melt away at once.
 */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) {
  float aspect = uResolution.x / uResolution.y;
  float cell = 1.0 / ${ROWS}.0;
  vec2 p = vec2(uv.x * aspect, uv.y);
  vec2 home = floor(p / cell);
  vec4 c = to(uv);
  // Pieces rise up to two cells and drift one to the side: look at the cells they may come from.
  for (int y = -2; y <= 0; y++)
    for (int x = -1; x <= 1; x++) {
      vec2 id = home + vec2(x, y);
      vec2 h = hash2(id + uSeed * 91.0);
      float start = (h.x * 0.6 + 0.4 * clamp(id.x * cell / aspect, 0.0, 1.0)) * ${LATE};
      float u = clamp((t - start) / (1.0 - ${LATE}), 0.0, 1.0);
      vec2 move = vec2((h.y - 0.5) * 1.6 * u, 1.8 * u * u) * cell;
      vec2 q = p - (id + 0.5) * cell - move;
      // A little larger while they still touch: neighbors would let the new picture show along their edges.
      float half_ = 0.5 * cell * (1.0 - u) + (u > 0.0 ? 0.0 : 0.75 / uResolution.y);
      float round_ = half_ * min(1.0, u * 4.0);
      vec2 d = abs(q) - half_ + round_;
      float dist = length(max(d, 0.0)) + min(max(d.x, d.y), 0.0) - round_;
      float inside = clamp(0.5 - dist * uResolution.y, 0.0, 1.0) * step(0.0001, half_);
      if (inside > 0.0) {
        vec2 at = (p - move) / vec2(aspect, 1.0);
        vec4 piece = from(at);
        // Dark pieces melt away as soon as they move; only what has light flies.
        float lit = smoothstep(0.03, 0.3, luma(piece.rgb));
        c = mix(c, piece, inside * mix(1.0, lit, smoothstep(0.0, 0.06, u)));
      }
    }
  return c;
}
`,
  draw2d(ctx, from, to, t, { width, height }, { seed }) {
    ctx.drawImage(to, 0, 0, width, height);
    const cell = height / ROWS_2D;
    const columns = Math.ceil(width / cell);
    ctx.save();
    ctx.beginPath();
    for (let y = 0; y < ROWS_2D; y += 1)
      for (let x = 0; x < columns; x += 1) {
        const h1 = hash(x, y, seed);
        const h2 = hash(y, x, seed + 0.5);
        const start = (h1 * 0.6 + 0.4 * ((x * cell) / width)) * LATE;
        const u = Math.max(0, Math.min(1, (t - start) / (1 - LATE)));
        if (u >= 1) continue;
        // Half a pixel more: pieces side by side would let the new picture shine through their edges.
        const half = (cell / 2) * (1 - u) + 0.5;
        const cx = (x + 0.5) * cell + (h2 - 0.5) * 1.6 * u * cell;
        const cy = height - (y + 0.5) * cell - 1.8 * u * u * cell;
        ctx.roundRect(cx - half, cy - half, half * 2, half * 2, half * Math.min(1, u * 4));
      }
    ctx.clip();
    // The pieces show the old picture where they are, not where they came from: one path, one drawing.
    ctx.drawImage(from, 0, 0, width, height);
    ctx.restore();
  },
};

function hash(x: number, y: number, seed: number): number {
  let h = Math.imul(x + 1, 374_761_393) ^ Math.imul(y + 7, 668_265_263) ^ Math.imul(Math.floor(seed * 9973), 2_246_822_519);
  h = Math.imul(h ^ (h >>> 13), 1_274_126_177);
  return ((h ^ (h >>> 16)) >>> 0) / 4_294_967_296;
}
