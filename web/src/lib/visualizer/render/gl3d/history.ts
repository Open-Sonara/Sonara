/**
 * What the music was, row by row along a path: terrain ridges, tunnel walls. A ring of rows, one per row of the path,
 * each holding the frequencies (32 bands, 0–255) of the moment it appeared at the far end, so the shape comes closer
 * with the land instead of changing under the viewer. Without analysis the rows are flat.
 */
import type { AnalysisFrame } from "../../analysis/frame";
import { glide } from "../../analysis/features";

export const HISTORY_ROWS = 128;
export const HISTORY_BANDS = 32;

export class History {
  readonly rows = HISTORY_ROWS;
  readonly bands = HISTORY_BANDS;
  readonly data = new Uint8Array(HISTORY_ROWS * HISTORY_BANDS);
  /** World units per row. */
  step = 1;
  changed = false;
  private last: number | null = null;
  private readonly heard = new Float32Array(HISTORY_BANDS);

  /** Fills every row up to `row` (the row that just appeared) with what is heard now. */
  advance(row: number, frame: AnalysisFrame, dt: number): void {
    this.changed = false;
    const k = glide(dt, 0.05);
    const bands = frame.bands;
    const live = frame.hasSpectrum && frame.basis !== "none";
    for (let i = 0; i < HISTORY_BANDS; i += 1) {
      const value = live ? Math.max(0, Math.min(1, bands[Math.min(bands.length - 1, i)] ?? 0)) : 0;
      this.heard[i] += (value - this.heard[i]) * k;
    }
    if (this.last === null || row < this.last || row - this.last > HISTORY_ROWS) this.last = row - HISTORY_ROWS;
    while (this.last < row) {
      this.last += 1;
      const at = (((this.last % HISTORY_ROWS) + HISTORY_ROWS) % HISTORY_ROWS) * HISTORY_BANDS;
      for (let i = 0; i < HISTORY_BANDS; i += 1) this.data[at + i] = Math.round(this.heard[i] * 255);
      this.changed = true;
    }
  }

  /** 0–1 at a band (0–1, low to high) and a row (any number, between rows linear). */
  at(band: number, row: number): number {
    const b = Math.max(0, Math.min(HISTORY_BANDS - 1, Math.round(band * (HISTORY_BANDS - 1))));
    const r0 = Math.floor(row);
    const f = row - r0;
    const a = this.data[(((r0 % HISTORY_ROWS) + HISTORY_ROWS) % HISTORY_ROWS) * HISTORY_BANDS + b];
    const c = this.data[((((r0 + 1) % HISTORY_ROWS) + HISTORY_ROWS) % HISTORY_ROWS) * HISTORY_BANDS + b];
    return (a + (c - a) * f) / 255;
  }
}

/** `heard(band, row)` in GLSL, 0–1, from the texture `uHistory` (r8, HISTORY_BANDS × HISTORY_ROWS, repeating). */
export const HISTORY_GLSL = `
uniform sampler2D uHistory;
float heard(float band, float row) {
  return texture(uHistory, vec2(clamp(band, 0.0, 1.0) * ${((HISTORY_BANDS - 1) / HISTORY_BANDS).toFixed(5)} + ${(0.5 / HISTORY_BANDS).toFixed(5)}, (row + 0.5) / ${HISTORY_ROWS.toFixed(1)})).r;
}
`;
