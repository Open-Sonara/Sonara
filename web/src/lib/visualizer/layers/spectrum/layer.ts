import { applyBandMap, createBandMap, type BandMap } from "../../analysis/features";
import type { AnalysisFrame } from "../../analysis/frame";
import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** Bars on a 2D canvas, the same in both backends. */
class Bars implements LayerInstance {
  dirty = true;
  private levels = new Float32Array(0);
  private goal = new Float32Array(0);
  private map: BandMap | null = null;
  private range: unknown = null;
  private still = 0;
  private readonly rgba = new Float32Array(4);

  constructor(private readonly env: LayerEnv<P>) {}

  private measure(frame: AnalysisFrame, count: number): void {
    const range = this.env.params.band("range");
    if (this.levels.length !== count) {
      this.levels = new Float32Array(count);
      this.goal = new Float32Array(count);
      this.map = null;
    }
    if (!this.map || this.range !== range || this.map.bins !== frame.bins || this.map.sampleRate !== frame.sampleRate) {
      this.map = createBandMap(count, frame.bins, frame.sampleRate, range);
      this.range = range;
    }
    if (frame.hasSpectrum) applyBandMap(this.map, frame.spectrum, this.goal, frame.lift);
    else this.goal.fill(0);
  }

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    this.measure(ctx.frame, params.num("bars"));
    const { levels, goal } = this;
    // Up at once, down evenly: the eye wants to see hits, and to read where they were.
    const fall = ctx.dt / params.num("fall");
    let moved = 0;
    for (let i = 0; i < levels.length; i += 1) {
      const next = Math.max(goal[i], levels[i] - fall, 0);
      moved = Math.max(moved, Math.abs(next - levels[i]));
      levels[i] = next;
    }
    this.still = moved > 0.0005 ? 0 : this.still + 1;
    // Two frames more than needed, for colors that glide and edits.
    this.dirty = this.still < 3 || ctx.dt > 0;
  }

  draw2d(ctx: CanvasRenderingContext2D, { width, height }: Size): void {
    const { params } = this.env;
    const { levels, rgba } = this;
    const n = levels.length;
    const step = width / n;
    const bar = Math.max(1, step * (1 - params.num("gap")));
    const round = (params.num("rounding") * bar) / 2;
    const centered = params.str("base") === "center";
    const full = height * params.num("height");
    const byLevel = params.str("color_by") === "level";
    const table = params.gradient("colors");
    const line = Math.max(1, height / 300);
    for (let i = 0; i < n; i += 1) {
      const c = table.at(byLevel ? levels[i] : n > 1 ? i / (n - 1) : 0, rgba);
      ctx.fillStyle = `rgba(${Math.round(c[0] * 255)},${Math.round(c[1] * 255)},${Math.round(c[2] * 255)},${c[3].toFixed(3)})`;
      const h = Math.max(line, levels[i] * full);
      const x = i * step + (step - bar) / 2;
      const y = centered ? (height - h) / 2 : height - h;
      const r = Math.min(round, h / 2);
      ctx.beginPath();
      if (r > 0.75) ctx.roundRect(x, y, bar, h, centered ? r : [r, r, 0, 0]);
      else ctx.rect(x, y, bar, h);
      ctx.fill();
    }
  }

  dispose(): void {
    // Nothing is held.
  }
}

export const create: LayerModule["create"] = (env) => new Bars(env as unknown as LayerEnv<P>);
