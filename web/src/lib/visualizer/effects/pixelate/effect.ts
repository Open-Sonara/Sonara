import { passEffect, softCopy } from "../../render/effect-pass";
import type { PARAMS } from "./spec";

export const { create } = passEffect<typeof PARAMS>({
  fragment: `
vec4 draw(vec2 uv) {
  float cell = max(2.0, floor(u_size / 100.0 * uResolution.y + 0.5));
  // Whole cells to both sides of the center, so nothing is cut on one side only.
  vec2 p = gl_FragCoord.xy - floor(uResolution * 0.5) + cell * 0.5;
  vec2 i = floor(p / cell);
  vec2 corner = i * cell - cell * 0.5 + floor(uResolution * 0.5);
  vec4 sum = vec4(0.0);
  for (int y = 0; y < 4; y++) for (int x = 0; x < 4; x++) sum += source(clamp((corner + (vec2(x, y) + 0.5) / 4.0 * cell) / uResolution, 0.0, 1.0));
  sum /= 16.0;
  vec2 q = abs(p - (i + 0.5) * cell);
  float size = cell * 0.5 * (1.0 - u_gap);
  float d = u_shape == 1 ? length(q) - size : max(q.x, q.y) - size - (u_gap > 0.0 ? 0.0 : 1.0);
  return vec4(sum.rgb * clamp(0.5 - d, 0.0, 1.0), sum.a);
}`,
  flat(to, source, { width, height }, { params, scratch }) {
    const cell = Math.max(2, Math.round((params.num("size") / 100) * height));
    const columns = 2 * Math.ceil(width / cell / 2 + 0.5) + 1;
    const rows = 2 * Math.ceil(height / cell / 2 + 0.5) + 1;
    const small = scratch.get(0, columns, rows);
    const x0 = width / 2 - (columns * cell) / 2;
    const y0 = height / 2 - (rows * cell) / 2;
    // Cells beyond the edge take the color at the edge.
    small.drawImage(source, 0, 0, columns, rows);
    // Halved first: a canvas looks at four pixels at most, and would miss what is between them.
    small.drawImage(cell > 4 ? softCopy(scratch, 2, source, cell / 2) : source, -x0 / cell, -y0 / cell, width / cell, height / cell);
    to.imageSmoothingEnabled = false;
    to.drawImage(small.canvas, x0, y0, columns * cell, rows * cell);
    to.imageSmoothingEnabled = true;
    const dots = params.str("shape") === "dot";
    const gap = params.num("gap");
    if (!dots && gap <= 0) return;
    const tile = scratch.get(1, cell, cell);
    tile.fillStyle = "#000";
    tile.fillRect(0, 0, cell, cell);
    tile.globalCompositeOperation = "destination-out";
    const size = (cell / 2) * (1 - gap);
    if (dots) {
      tile.beginPath();
      tile.arc(cell / 2, cell / 2, size, 0, Math.PI * 2);
      tile.fill();
    } else tile.fillRect(cell / 2 - size, cell / 2 - size, size * 2, size * 2);
    const pattern = to.createPattern(tile.canvas, "repeat");
    if (!pattern) return;
    to.globalCompositeOperation = "source-atop";
    to.fillStyle = pattern;
    to.translate(x0, y0);
    to.fillRect(0, 0, columns * cell, rows * cell);
  },
});
