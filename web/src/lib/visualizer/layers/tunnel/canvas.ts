/**
 * The tunnel without WebGL: rings along the same curve, through the same camera, from far to near. The wall between two
 * rings is filled so that near rings cover far ones; rings are as bright as the music was when they appeared.
 */
import { curveAt } from "../../render/gl3d/camera";
import { History } from "../../render/gl3d/history";
import { project } from "../../render/gl3d/math";
import { segmentsFor } from "../../render/gl3d/mesh";
import type { LayerEnv, LayerInstance, Size, UpdateContext } from "../../render/types";
import { RADIUS, RING_EVERY, TUBE_DEPTH } from "./tube";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

export class Tunnel2d implements LayerInstance {
  target = { scale: 1 };
  private readonly history = new History();
  private ctx: UpdateContext | null = null;
  private sides = 0;
  private rings = 0;
  private xs = new Float32Array(0);
  private ys = new Float32Array(0);
  private ok = new Uint8Array(0);
  private readonly c = new Float32Array(3);
  private readonly ahead = new Float32Array(3);
  private readonly point = new Float32Array(3);
  private detail = -1;

  constructor(private readonly env: LayerEnv<P>) {}

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    if (ctx.quality.detail3d !== this.detail) {
      this.detail = ctx.quality.detail3d;
      this.sides = segmentsFor(this.detail, 10, 18);
      this.rings = segmentsFor(this.detail, 22, 40);
      this.history.step = TUBE_DEPTH / (this.rings * 2);
      const n = (this.sides + 1) * (this.rings + 1);
      this.xs = new Float32Array(n);
      this.ys = new Float32Array(n);
      this.ok = new Uint8Array(this.rings + 1);
    }
    this.target.scale = ctx.quality.scale < 0.7 ? 0.75 : 1;
    if (ctx.space) this.history.advance(Math.floor(-ctx.space.eye[2] / this.history.step) - 2 + this.rings * 2, ctx.frame, ctx.dt);
  }

  draw2d(g: CanvasRenderingContext2D, size: Size): void {
    const space = this.ctx?.space;
    if (!space) return;
    const { params } = this.env;
    const colors = params.gradient("colors");
    const { width: W, height: H } = size;
    const { sides, rings, xs, ys, ok, history } = this;
    const step = history.step * 2;
    const first = Math.floor(-space.eye[2] / step) - 1;
    const m = space.viewProjection;
    const width = params.num("width") * RADIUS;
    const music = params.num("music");
    const shape = params.str("shape");
    const twist = params.num("twist");
    const n = shape === "hexagon" ? 6 : shape === "square" ? 4 : 0;
    for (let j = 0; j <= rings; j += 1) {
      const s = (first + j) * step;
      curveAt(this.c, s);
      curveAt(this.ahead, s + 0.5);
      let tx = this.ahead[0] - this.c[0];
      let ty = this.ahead[1] - this.c[1];
      let tz = this.ahead[2] - this.c[2];
      const len = Math.hypot(tx, ty, tz) || 1;
      tx /= len;
      ty /= len;
      tz /= len;
      // right = t × up, up' = right × t
      let rx = -tz;
      let rz = tx;
      const rl = Math.hypot(rx, rz) || 1;
      rx /= rl;
      rz /= rl;
      const ux = -rz * ty;
      const uy = rz * tx - rx * tz;
      const uz = rx * ty;
      ok[j] = 1;
      for (let i = 0; i <= sides; i += 1) {
        const a = (i / sides) * Math.PI * 2;
        const turn = a + twist * s * 0.05;
        let r = width;
        if (n) {
          const k = (Math.PI * 2) / n;
          r *= Math.cos(Math.PI / n) / Math.cos((((turn + k / 2) % k) + k) % k - k / 2);
        }
        const band = 1 - Math.abs((((a / (Math.PI * 2) + 0.25) % 1) * 2) - 1);
        r *= 1 - music * history.at(band, (first + j) * 2) * 0.32;
        const dx = rx * Math.cos(a) + ux * Math.sin(a);
        const dy = uy * Math.sin(a);
        const dz = rz * Math.cos(a) + uz * Math.sin(a);
        const w = project(this.point, m, this.c[0] + dx * r, this.c[1] + dy * r, this.c[2] + dz * r);
        if (w < 0.05) ok[j] = 0;
        xs[j * (sides + 1) + i] = (this.point[0] * 0.5 + 0.5) * W;
        ys[j * (sides + 1) + i] = (0.5 - this.point[1] * 0.5) * H;
      }
    }
    g.fillStyle = colors.css(0.5);
    g.globalAlpha = 0.25;
    g.fillRect(0, 0, W, H);
    g.globalAlpha = 1;
    const lineWidth = Math.max(1, size.ratio * 1.5);
    const ringsOn = params.num("rings");
    for (let j = rings - 1; j >= 0; j -= 1) {
      if (!ok[j] || !ok[j + 1]) continue;
      const fog = Math.min(1, (j / rings) * 1.15);
      const a = j * (sides + 1);
      const b = (j + 1) * (sides + 1);
      for (let i = 0; i < sides; i += 1) {
        g.beginPath();
        g.moveTo(xs[a + i], ys[a + i]);
        g.lineTo(xs[a + i + 1], ys[a + i + 1]);
        g.lineTo(xs[b + i + 1], ys[b + i + 1]);
        g.lineTo(xs[b + i], ys[b + i]);
        g.closePath();
        g.fillStyle = colors.css(((i / sides + j * 0.03) % 1) * 0.6);
        g.globalAlpha = (1 - fog) * 0.35 + 0.05;
        g.fill();
      }
      g.globalAlpha = 1;
      if (((first + j) * 2) % RING_EVERY === 0 && ringsOn > 0) {
        const level = history.at(0.12, (first + j) * 2);
        g.strokeStyle = colors.css((j * 0.17) % 1);
        g.globalAlpha = Math.min(1, (1 - fog) * ringsOn * (0.35 + 1.4 * level));
        g.lineWidth = lineWidth * (1 + level);
        g.beginPath();
        g.moveTo(xs[a], ys[a]);
        for (let i = 1; i <= sides; i += 1) g.lineTo(xs[a + i], ys[a + i]);
        g.stroke();
        g.globalAlpha = 1;
      }
    }
  }

  dispose(): void {
    this.ctx = null;
  }
}
