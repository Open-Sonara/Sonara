import { glide } from "../../analysis/features";
import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import { shaderLayer } from "../../render/gl/shader-layer";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** Two rounds of bent noise: large, slow shapes without visible lattice. */
const FRAGMENT = `
float field(vec2 p) {
  float t = uPhase * 0.22;
  vec2 bend = vec2(noise(p * 0.9 + vec2(0.0, t)), noise(p * 0.9 + vec2(5.2, -t * 0.8)));
  vec2 more = vec2(noise(p * 0.7 + bend * 1.8 + vec2(1.7, t * 0.6)), noise(p * 0.7 + bend * 1.8 + vec2(8.3, 2.8 - t * 0.5)));
  return noise(p * 0.55 + more * 1.9 + t * 0.15) * 0.75 + bend.x * more.y * 0.45;
}
vec4 draw(vec2 uv) {
  vec2 p = centered(uv);
  float x;
  if (u_shape == 0) x = field(p / u_scale * 1.1 + 7.0);
  else if (u_shape == 1) {
    float a = radians(u_angle);
    vec2 d = vec2(cos(a), sin(a));
    float reach = abs(d.x) * uResolution.x / uResolution.y + abs(d.y);
    x = 0.5 + 0.5 * dot(p, d) / reach / u_scale + 0.04 * sin(uPhase * 0.6);
  } else x = length(p) * 0.62 / u_scale + 0.03 * sin(uPhase * 0.6);
  x = clamp(x + (u_spread - 0.5) * 0.7, 0.0, 1.0);
  vec4 c = pick(u_colors, smoothstep(0.0, 1.0, x));
  c.rgb *= u_brightness;
  c.rgb += grain() / 255.0 * c.a;
  return c;
}
`;

const gl = shaderLayer<P>({ fragment: FRAGMENT, target: (quality) => ({ scale: quality.shaderSteps < 0.7 ? 0.5 : 1 }) });

/** Without WebGL: large soft dots that wander, a few of them, on the first color. */
class Clouds2d implements LayerInstance {
  dirty = true;
  target = { scale: 0.25 };
  private phase: number;
  private version = -1;
  private brightness = -1;
  private level = 0;
  private readonly rgba = new Float32Array(4);

  constructor(private readonly env: LayerEnv<P>) {
    this.phase = env.seed * 100;
  }

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const speed = params.num("speed");
    this.phase += ctx.dt * speed;
    this.level += (params.num("spread") - this.level) * glide(ctx.dt, 0.1);
    const { version } = params.gradient("colors");
    const brightness = params.num("brightness");
    this.dirty = speed > 0 || version !== this.version || brightness !== this.brightness;
    this.version = version;
    this.brightness = brightness;
  }

  private css(at: number, alpha: number): string {
    const c = this.env.params.gradient("colors").at(at, this.rgba);
    const k = this.brightness * 255;
    return `rgba(${Math.round(c[0] * k)},${Math.round(c[1] * k)},${Math.round(c[2] * k)},${(c[3] * alpha).toFixed(3)})`;
  }

  draw2d(ctx: CanvasRenderingContext2D, { width, height }: Size): void {
    const { params } = this.env;
    const shape = params.str("shape");
    const scale = params.num("scale");
    const shift = (params.num("spread") - 0.5) * 0.7;
    if (shape === "clouds") {
      ctx.fillStyle = this.css(0.1 + shift, 1);
      ctx.fillRect(0, 0, width, height);
      const t = this.phase * 0.22;
      for (let i = 0; i < 7; i += 1) {
        const x = (0.5 + 0.46 * Math.sin(t * (0.5 + 0.13 * i) + i * 2.4)) * width;
        const y = (0.5 + 0.46 * Math.cos(t * (0.4 + 0.11 * i) + i * 1.7)) * height;
        const r = (0.34 + 0.05 * (i % 3)) * Math.max(width, height) * scale;
        const at = 0.25 + (i / 6) * 0.7 + shift;
        const glow = ctx.createRadialGradient(x, y, 0, x, y, r);
        // Several stops: two make a visible cone.
        glow.addColorStop(0, this.css(at, 0.62));
        glow.addColorStop(0.35, this.css(at, 0.4));
        glow.addColorStop(0.7, this.css(at, 0.11));
        glow.addColorStop(1, this.css(at, 0));
        ctx.fillStyle = glow;
        ctx.fillRect(0, 0, width, height);
      }
      return;
    }
    const a = (params.num("angle") * Math.PI) / 180;
    const reach = ((Math.abs(Math.cos(a)) * width + Math.abs(Math.sin(a)) * height) / 2) * scale;
    const dx = Math.cos(a) * reach;
    const dy = -Math.sin(a) * reach;
    const cx = width / 2;
    const cy = height / 2;
    const fill = shape === "linear" ? ctx.createLinearGradient(cx - dx, cy - dy, cx + dx, cy + dy) : ctx.createRadialGradient(cx, cy, 0, cx, cy, (height / 2 / 0.62) * scale);
    for (let i = 0; i <= 12; i += 1) {
      const x = Math.max(0, Math.min(1, i / 12 + shift));
      fill.addColorStop(i / 12, this.css(x * x * (3 - 2 * x), 1));
    }
    ctx.fillStyle = fill;
    ctx.fillRect(0, 0, width, height);
  }

  dispose(): void {
    // Nothing is held.
  }
}

export const create: LayerModule["create"] = (env) => (env.gl ? gl.create(env) : new Clouds2d(env as unknown as LayerEnv<P>));
