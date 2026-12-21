/**
 * The solids without WebGL: the same arrangement through the same camera, drawn from far to near. Balls are shaded
 * discs with a highlight toward the sun, boxes, prisms and stars their faces turned to the camera, rings a thick line.
 * A floor is a flat disc with soft shadows; there is no mirror image.
 */
import { project } from "../../render/gl3d/math";
import type { LayerEnv, LayerInstance, Size, UpdateContext } from "../../render/types";
import { MAX_SOLIDS, STRIDE, Solids } from "./arrange";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** Faces as outline points (x, y, z each) in the solid's own space, about 1 across, and their normals. */
interface Face {
  points: Float32Array;
  normal: Float32Array;
  /** The cover can lie on it (four corners: bottom left, bottom right, top right, top left). */
  cover: boolean;
}

function face(points: number[], normal: number[], cover = false): Face {
  return { points: new Float32Array(points), normal: new Float32Array(normal), cover };
}

function boxFaces(): Face[] {
  const h = 0.5;
  return [
    face([-h, -h, h, h, -h, h, h, h, h, -h, h, h], [0, 0, 1], true),
    face([h, -h, -h, -h, -h, -h, -h, h, -h, h, h, -h], [0, 0, -1], true),
    face([h, -h, h, h, -h, -h, h, h, -h, h, h, h], [1, 0, 0], true),
    face([-h, -h, -h, -h, -h, h, -h, h, h, -h, h, -h], [-1, 0, 0], true),
    face([-h, h, h, h, h, h, h, h, -h, -h, h, -h], [0, 1, 0], true),
    face([-h, -h, -h, h, -h, -h, h, -h, h, -h, -h, h], [0, -1, 0], true),
  ];
}

/** A prism standing up (corners in x, z) or a star facing +z (corners in x, y): sides first, then the two caps. */
function extruded(corners: number, inner: number, radius: number, depth: number, upright: boolean): Face[] {
  const steps = inner < 1 ? corners * 2 : corners;
  const ring: number[] = [];
  for (let i = 0; i < steps; i += 1) {
    const a = Math.PI / 2 + (i / steps) * Math.PI * 2;
    const r = inner < 1 && i % 2 === 1 ? radius * inner : radius;
    ring.push(Math.cos(a) * r, Math.sin(a) * r);
  }
  // (u, v, along) → x, y, z
  const at = (u: number, v: number, w: number) => (upright ? [u, w, -v] : [u, v, w]);
  const out: Face[] = [];
  const z = depth / 2;
  for (let i = 0; i < steps; i += 1) {
    const k = (i + 1) % steps;
    const [u0, v0, u1, v1] = [ring[i * 2], ring[i * 2 + 1], ring[k * 2], ring[k * 2 + 1]];
    const len = Math.hypot(u1 - u0, v1 - v0) || 1;
    out.push(face([...at(u0, v0, z), ...at(u0, v0, -z), ...at(u1, v1, -z), ...at(u1, v1, z)], at((v1 - v0) / len, -(u1 - u0) / len, 0)));
  }
  for (const side of [1, -1]) {
    const points: number[] = [];
    for (let i = 0; i < steps; i += 1) {
      const j = side > 0 ? i : steps - 1 - i;
      points.push(...at(ring[j * 2], ring[j * 2 + 1], z * side));
    }
    out.push(face(points, at(0, 0, side)));
  }
  return out;
}

const RING_POINTS = 28;
/** Toward the sun, as the WebGL version has it. */
const SUN = new Float32Array([-0.396, 0.788, 0.472]);
/** The floor: three discs, each more opaque toward the middle. */
const FLOOR_STEPS = [1, 0.35, 0.75, 0.5, 0.5, 0.6];

export class Objects2d implements LayerInstance {
  target = { scale: 1 };
  private ctx: UpdateContext | null = null;
  private readonly solids: Solids;
  private readonly order = new Uint16Array(MAX_SOLIDS);
  private readonly depth = new Float32Array(MAX_SOLIDS);
  private readonly screen = new Float32Array(MAX_SOLIDS * 3);
  private readonly point = new Float32Array(3);
  private readonly turn = new Float32Array(9);
  private readonly outline = new Float32Array(32 * 2);
  private readonly faces: Record<string, Face[]> = {
    box: boxFaces(),
    prism: extruded(6, 1, 0.5, 0.9, true),
    star: extruded(5, 0.45, 0.55, 0.26, false),
  };
  private floorColor = "#000";
  private floorFor = -1;
  private floorY = 0;

  constructor(private readonly env: LayerEnv<P>) {
    this.solids = new Solids(env.seed);
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    const { params } = this.env;
    const arrangement = params.str("arrangement");
    this.solids.update({ kind: arrangement, count: params.num("count"), size: params.num("size"), react: params.str("react"), amount: params.num("amount"), spin: params.num("spin"), middle: params.bool("middle") }, ctx.frame, ctx.dt, ctx.time);
    this.floorY = this.solids.bottom - (arrangement === "grid" ? 0 : 0.15);
    this.target.scale = ctx.quality.scale < 0.7 ? 0.75 : 1;
  }

  draw2d(c: CanvasRenderingContext2D, size: Size): void {
    const space = this.ctx?.space;
    if (!space) return;
    const { params } = this.env;
    const { width: W, height: H } = size;
    const m = space.viewProjection;
    const n = this.solids.count;
    const d = this.solids.data;
    // Pixels per world unit at distance 1.
    const lens = H / 2 / Math.tan((space.fov * Math.PI) / 360);
    for (let i = 0; i < n; i += 1) {
      const o = i * STRIDE;
      const w = project(this.point, m, d[o], d[o + 1], d[o + 2]);
      this.depth[i] = w;
      this.screen[i * 3] = (this.point[0] * 0.5 + 0.5) * W;
      this.screen[i * 3 + 1] = (0.5 - this.point[1] * 0.5) * H;
      this.screen[i * 3 + 2] = w > 0.05 ? lens / w : 0;
      this.order[i] = i;
    }
    // Far to near; nearly sorted from the last frame, so insertion is quick.
    for (let i = 1; i < n; i += 1) {
      const k = this.order[i];
      let j = i - 1;
      while (j >= 0 && this.depth[this.order[j]] < this.depth[k]) {
        this.order[j + 1] = this.order[j];
        j -= 1;
      }
      this.order[j + 1] = k;
    }
    const v = space.view;
    // The sun as seen on the picture: where highlights go.
    const sun = SUN;
    let sx = v[0] * sun[0] + v[4] * sun[1] + v[8] * sun[2];
    let sy = -(v[1] * sun[0] + v[5] * sun[1] + v[9] * sun[2]);
    const len = Math.hypot(sx, sy) || 1;
    sx /= len;
    sy /= len;
    if (params.bool("floor")) this.drawFloor(c, W, H, lens);
    const shape = params.str("shape");
    const material = params.str("material");
    const colors = params.gradient("colors");
    for (let k = 0; k < n; k += 1) {
      const i = this.order[k];
      const r = this.screen[i * 3 + 2];
      if (r <= 0) continue;
      const o = i * STRIDE;
      const color = colors.css(d[o + 8]);
      const level = d[o + 9] * params.num("amount");
      if (shape === "sphere" || shape === "torus") {
        const x = this.screen[i * 3];
        const y = this.screen[i * 3 + 1];
        const radius = r * d[o + 3] * 0.5;
        if (x + radius < 0 || x - radius > W || y + radius < 0 || y - radius > H) continue;
        if (shape === "sphere") this.ball(c, x, y, radius, color, material, level, sx, sy);
        else this.ring(c, m, d, o, W, H, lens, color, material);
      } else this.solid(c, m, d, o, W, H, this.faces[shape] ?? this.faces.box, color, material, sun);
    }
    c.globalAlpha = 1;
    c.globalCompositeOperation = "source-over";
  }

  private drawFloor(c: CanvasRenderingContext2D, W: number, H: number, lens: number): void {
    const space = this.ctx!.space!;
    const { palette } = this.env;
    if (this.floorFor !== palette.version) {
      const b = palette.background;
      this.floorFor = palette.version;
      const lift = (x: number) => Math.round(Math.min(1, x * 0.88 + 0.06) * 255);
      this.floorColor = `rgb(${lift(b[0])},${lift(b[1])},${lift(b[2])})`;
    }
    const m = space.viewProjection;
    const y = this.floorY;
    const reach = Math.max(2.5, this.solids.spread * 1.8);
    c.fillStyle = this.floorColor;
    for (let step = 0; step < FLOOR_STEPS.length; step += 2) {
      const part = FLOOR_STEPS[step];
      c.globalAlpha = FLOOR_STEPS[step + 1];
      c.beginPath();
      for (let i = 0; i < 32; i += 1) {
        const a = (i / 32) * Math.PI * 2;
        project(this.point, m, Math.cos(a) * reach * part, y, Math.sin(a) * reach * part);
        const px = (this.point[0] * 0.5 + 0.5) * W;
        const py = (0.5 - this.point[1] * 0.5) * H;
        if (i === 0) c.moveTo(px, py);
        else c.lineTo(px, py);
      }
      c.closePath();
      c.fill();
    }
    // Soft shadows: the lower a solid, the darker its spot.
    const d = this.solids.data;
    const eye = space.eye;
    c.fillStyle = "#000";
    for (let i = 0; i < this.solids.count; i += 1) {
      const o = i * STRIDE;
      const lift = Math.max(0, d[o + 1] - y - d[o + 3] * d[o + 7] * 0.5);
      const w = project(this.point, m, d[o], y, d[o + 2]);
      if (w <= 0.05) continue;
      const radius = (d[o + 3] * (0.55 + lift * 0.3) * lens) / w;
      const flat = Math.max(0.12, Math.min(1, Math.abs(eye[1] - y) / Math.max(0.1, Math.hypot(eye[0] - d[o], eye[2] - d[o + 2]))));
      c.globalAlpha = 0.4 * Math.exp(-lift / Math.max(0.1, d[o + 3] * 2));
      c.beginPath();
      c.ellipse((this.point[0] * 0.5 + 0.5) * W, (0.5 - this.point[1] * 0.5) * H, radius, radius * flat, 0, 0, Math.PI * 2);
      c.fill();
    }
    c.globalAlpha = 1;
  }

  private ball(c: CanvasRenderingContext2D, x: number, y: number, r: number, color: string, material: string, level: number, sx: number, sy: number): void {
    const glow = material === "glow";
    const glass = material === "glass";
    if (glow) {
      c.globalCompositeOperation = "lighter";
      c.fillStyle = color;
      c.globalAlpha = 0.12 + level * 0.15;
      c.beginPath();
      c.arc(x, y, r * 1.7, 0, Math.PI * 2);
      c.fill();
      c.globalAlpha = 0.25;
      c.beginPath();
      c.arc(x, y, r * 1.25, 0, Math.PI * 2);
      c.fill();
    }
    c.fillStyle = color;
    c.globalAlpha = glass ? 0.22 : 1;
    c.beginPath();
    c.arc(x, y, r, 0, Math.PI * 2);
    c.fill();
    if (glass) {
      c.globalAlpha = 0.8;
      c.strokeStyle = color;
      c.lineWidth = Math.max(1, r * 0.08);
      c.stroke();
    } else if (!glow) {
      // The side away from the sun darker, the lit part drawn over it.
      c.fillStyle = "#000";
      c.globalAlpha = material === "metal" ? 0.55 : 0.42;
      c.fill();
      c.fillStyle = color;
      c.globalAlpha = 1;
      c.beginPath();
      c.arc(x + sx * r * 0.14, y + sy * r * 0.14, r * 0.84, 0, Math.PI * 2);
      c.fill();
    }
    c.globalCompositeOperation = glow ? "lighter" : "source-over";
    if (material !== "matte") {
      c.fillStyle = "#fff";
      c.globalAlpha = glow ? 0.35 : material === "metal" ? 0.75 : 0.5;
      c.beginPath();
      c.arc(x + sx * r * 0.42, y + sy * r * 0.42, r * (material === "metal" ? 0.14 : 0.2), 0, Math.PI * 2);
      c.fill();
    }
    c.globalCompositeOperation = "source-over";
  }

  private turnOf(d: Float32Array, o: number): Float32Array {
    const cy = Math.cos(d[o + 4]), sy = Math.sin(d[o + 4]);
    const cp = Math.cos(d[o + 5]), sp = Math.sin(d[o + 5]);
    const cr = Math.cos(d[o + 6]), sr = Math.sin(d[o + 6]);
    // Rows of yaw · pitch · roll, as the vertex shader has it.
    const t = this.turn;
    t[0] = cy * cr + sy * sp * sr;
    t[1] = -cy * sr + sy * sp * cr;
    t[2] = sy * cp;
    t[3] = cp * sr;
    t[4] = cp * cr;
    t[5] = -sp;
    t[6] = -sy * cr + cy * sp * sr;
    t[7] = sy * sr + cy * sp * cr;
    t[8] = cy * cp;
    return t;
  }

  private ring(c: CanvasRenderingContext2D, m: Float32Array, d: Float32Array, o: number, W: number, H: number, lens: number, color: string, material: string): void {
    const t = this.turnOf(d, o);
    const s = d[o + 3];
    let width = 0;
    c.beginPath();
    for (let i = 0; i <= RING_POINTS; i += 1) {
      const a = (i / RING_POINTS) * Math.PI * 2;
      const lx = Math.sin(a) * 0.36 * s;
      const lz = Math.cos(a) * 0.36 * s;
      const w = project(this.point, m, d[o] + t[0] * lx + t[2] * lz, d[o + 1] + t[3] * lx + t[5] * lz, d[o + 2] + t[6] * lx + t[8] * lz);
      if (w <= 0.05) return;
      width = Math.max(width, (0.28 * s * lens) / w);
      const px = (this.point[0] * 0.5 + 0.5) * W;
      const py = (0.5 - this.point[1] * 0.5) * H;
      if (i === 0) c.moveTo(px, py);
      else c.lineTo(px, py);
    }
    c.lineJoin = "round";
    c.globalCompositeOperation = material === "glow" ? "lighter" : "source-over";
    c.strokeStyle = color;
    c.globalAlpha = material === "glass" ? 0.35 : 1;
    c.lineWidth = Math.max(1, width);
    c.stroke();
    if (material !== "matte") {
      c.strokeStyle = "#fff";
      c.globalAlpha = 0.28;
      c.lineWidth = Math.max(1, width * 0.25);
      c.stroke();
    }
    c.globalCompositeOperation = "source-over";
  }

  private solid(c: CanvasRenderingContext2D, m: Float32Array, d: Float32Array, o: number, W: number, H: number, faces: Face[], color: string, material: string, sun: Float32Array): void {
    const t = this.turnOf(d, o);
    const s = d[o + 3];
    const sy = s * d[o + 7];
    const eye = this.ctx!.space!.eye;
    const artwork = this.env.params.bool("cover") ? this.env.media.artwork : null;
    for (let index = 0; index < faces.length; index += 1) {
      const f = faces[index];
      const nx = f.normal[0], ny = f.normal[1] / Math.max(0.2, d[o + 7]), nz = f.normal[2];
      const wx = t[0] * nx + t[1] * ny + t[2] * nz;
      const wy = t[3] * nx + t[4] * ny + t[5] * nz;
      const wz = t[6] * nx + t[7] * ny + t[8] * nz;
      const p = f.points;
      // Seen from the front?
      const cx = d[o] + t[0] * p[0] * s + t[1] * p[1] * sy + t[2] * p[2] * s;
      const cyy = d[o + 1] + t[3] * p[0] * s + t[4] * p[1] * sy + t[5] * p[2] * s;
      const cz = d[o + 2] + t[6] * p[0] * s + t[7] * p[1] * sy + t[8] * p[2] * s;
      if ((eye[0] - cx) * wx + (eye[1] - cyy) * wy + (eye[2] - cz) * wz <= 0) continue;
      const corners = p.length / 3;
      let ok = true;
      for (let k = 0; k < corners; k += 1) {
        const x = p[k * 3] * s, y = p[k * 3 + 1] * sy, z = p[k * 3 + 2] * s;
        const w = project(this.point, m, d[o] + t[0] * x + t[1] * y + t[2] * z, d[o + 1] + t[3] * x + t[4] * y + t[5] * z, d[o + 2] + t[6] * x + t[7] * y + t[8] * z);
        if (w <= 0.05) ok = false;
        this.outline[k * 2] = (this.point[0] * 0.5 + 0.5) * W;
        this.outline[k * 2 + 1] = (0.5 - this.point[1] * 0.5) * H;
      }
      if (!ok) continue;
      c.beginPath();
      for (let k = 0; k < corners; k += 1) {
        if (k === 0) c.moveTo(this.outline[0], this.outline[1]);
        else c.lineTo(this.outline[k * 2], this.outline[k * 2 + 1]);
      }
      c.closePath();
      const wl = Math.hypot(wx, wy, wz) || 1;
      const lit = Math.max(0, (wx * sun[0] + wy * sun[1] + wz * sun[2]) / wl);
      c.globalCompositeOperation = material === "glow" ? "lighter" : "source-over";
      c.fillStyle = color;
      c.globalAlpha = material === "glass" ? 0.25 : 1;
      c.fill();
      if (artwork && f.cover && corners === 4) {
        // The cover laid on the face: an affine fit to three corners is close enough at this size.
        const o2 = this.outline;
        c.save();
        c.clip();
        c.globalAlpha = 1;
        // Corners: bottom left, bottom right, top right, top left; the picture's top left goes to the last.
        c.transform((o2[2] - o2[0]) / artwork.width, (o2[3] - o2[1]) / artwork.width, (o2[0] - o2[6]) / artwork.height, (o2[1] - o2[7]) / artwork.height, o2[6], o2[7]);
        c.drawImage(artwork, 0, 0);
        c.restore();
      }
      if (material !== "glow") {
        c.fillStyle = "#000";
        c.globalAlpha = (1 - lit) * (material === "metal" ? 0.6 : 0.45) * (material === "glass" ? 0.4 : 1);
        c.fill();
      }
      if (material !== "matte") {
        c.strokeStyle = material === "glass" ? color : "#fff";
        c.globalAlpha = material === "glass" ? 0.85 : 0.12 + lit * 0.25;
        c.lineWidth = 1;
        c.stroke();
      }
    }
    c.globalCompositeOperation = "source-over";
  }

  dispose(): void {
    this.ctx = null;
  }
}
