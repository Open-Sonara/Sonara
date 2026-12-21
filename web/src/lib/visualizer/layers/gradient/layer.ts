import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import { shaderLayer } from "../../render/gl/shader-layer";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** Seven places that wander, each with a color of the gradient; what lies between them is their mix, slightly stirred. */
const FRAGMENT = `
vec4 clouds(vec2 p) {
  float aspect = uResolution.x / uResolution.y;
  float t = uPhase * 0.22;
  p += 0.22 * sin(p.yx * 1.6 + vec2(t * 0.9, 1.7 - t * 0.7)) + 0.09 * sin(p.yx * 3.7 + vec2(4.0 - t * 1.3, t * 1.1));
  vec4 sum = vec4(0.0);
  float all = 0.0;
  for (float i = 0.0; i < 7.0; i += 1.0) {
    vec2 at = vec2(sin(t * (0.5 + 0.13 * i) + i * 2.4) * aspect, -cos(t * (0.4 + 0.11 * i) + i * 1.7)) * 0.92;
    vec2 d = (p - at) / u_scale;
    float w = exp(-dot(d, d) * 3.2) + 1e-5;
    vec4 c = pick(u_colors, i / 6.0 + (u_spread - 0.5) * 0.7);
    // Mixed as light: averages of the numbers themselves look muddy.
    sum += vec4(c.rgb * c.rgb, c.a) * w;
    all += w;
  }
  sum /= all;
  return vec4(sqrt(sum.rgb), sum.a);
}
vec4 draw(vec2 uv) {
  vec2 p = centered(uv);
  vec4 c;
  if (u_shape == 0) c = clouds(p);
  else {
    float x;
    if (u_shape == 1) {
      float a = radians(u_angle);
      vec2 d = vec2(cos(a), sin(a));
      float reach = abs(d.x) * uResolution.x / uResolution.y + abs(d.y);
      x = 0.5 + 0.5 * dot(p, d) / reach / u_scale + 0.04 * sin(uPhase * 0.6);
    } else x = length(p) * 0.62 / u_scale + 0.03 * sin(uPhase * 0.6);
    c = pick(u_colors, smoothstep(0.0, 1.0, clamp(x + (u_spread - 0.5) * 0.7, 0.0, 1.0)));
  }
  c.rgb *= u_brightness;
  c.rgb += grain() / 255.0 * c.a;
  return c;
}
`;

const gl = shaderLayer<P>({ fragment: FRAGMENT, target: (quality) => ({ scale: quality.shaderSteps < 0.7 ? 0.5 : 1 }) });

const POINTS = 7;

/**
 * The same sums without WebGL, for a picture of about a hundred points across: it is so soft that nobody sees it was
 * enlarged. (Canvas gradients on top of each other would leave a pattern.)
 */
class Field2d implements LayerInstance {
  dirty = true;
  target = { scale: 0.075 };
  private phase: number;
  private seen = "";
  private image: ImageData | null = null;
  private readonly at = new Float32Array(POINTS * 2);
  private readonly light = new Float32Array(POINTS * 4);
  private readonly rgba = new Float32Array(4);

  constructor(private readonly env: LayerEnv<P>) {
    this.phase = env.seed * 100;
  }

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const step = ctx.dt * params.num("speed");
    this.phase += step;
    const now = `${params.gradient("colors").version} ${params.num("brightness")} ${params.num("scale")} ${params.num("spread")} ${params.num("angle")} ${params.str("shape")}`;
    this.dirty = step > 0 || now !== this.seen;
    this.seen = now;
  }

  draw2d(ctx: CanvasRenderingContext2D, { width, height, aspect }: Size): void {
    if (this.image?.width !== width || this.image.height !== height) this.image = ctx.createImageData(width, height);
    const { image, at, light, rgba } = this;
    const { data } = image;
    const { params } = this.env;
    const table = params.gradient("colors");
    const brightness = params.num("brightness") * 255;
    const scale = params.num("scale");
    const shift = (params.num("spread") - 0.5) * 0.7;
    const shape = params.str("shape");
    const t = this.phase * 0.22;
    const a = (params.num("angle") * Math.PI) / 180;
    const dx = Math.cos(a);
    const dy = Math.sin(a);
    const reach = (Math.abs(dx) * aspect + Math.abs(dy)) * scale;
    const drift = Math.sin(this.phase * 0.6);
    for (let i = 0; i < POINTS; i += 1) {
      at[i * 2] = Math.sin(t * (0.5 + 0.13 * i) + i * 2.4) * aspect * 0.92;
      at[i * 2 + 1] = -Math.cos(t * (0.4 + 0.11 * i) + i * 1.7) * 0.92;
      const c = table.at(i / (POINTS - 1) + shift, rgba);
      for (let k = 0; k < 3; k += 1) light[i * 4 + k] = c[k] * c[3] * c[k] * c[3];
      light[i * 4 + 3] = c[3];
    }
    for (let y = 0, p = 0; y < height; y += 1) {
      const v = 1 - ((y + 0.5) / height) * 2;
      for (let x = 0; x < width; x += 1, p += 4) {
        const u = (((x + 0.5) / width) * 2 - 1) * aspect;
        if (shape !== "clouds") {
          const s = shape === "linear" ? 0.5 + (0.5 * (u * dx + v * dy)) / reach + 0.04 * drift : (Math.hypot(u, v) * 0.62) / scale + 0.03 * drift;
          const m = Math.max(0, Math.min(1, s + shift));
          const c = table.at(m * m * (3 - 2 * m), rgba);
          for (let k = 0; k < 3; k += 1) data[p + k] = c[k] * brightness;
          data[p + 3] = c[3] * 255;
          continue;
        }
        const px = u + 0.22 * Math.sin(v * 1.6 + t * 0.9) + 0.09 * Math.sin(v * 3.7 + 4 - t * 1.3);
        const py = v + 0.22 * Math.sin(u * 1.6 + 1.7 - t * 0.7) + 0.09 * Math.sin(u * 3.7 + t * 1.1);
        let r = 0;
        let g = 0;
        let b = 0;
        let o = 0;
        let all = 0;
        for (let i = 0; i < POINTS; i += 1) {
          const ex = (px - at[i * 2]) / scale;
          const ey = (py - at[i * 2 + 1]) / scale;
          const w = Math.exp(-(ex * ex + ey * ey) * 3.2) + 1e-5;
          r += light[i * 4] * w;
          g += light[i * 4 + 1] * w;
          b += light[i * 4 + 2] * w;
          o += light[i * 4 + 3] * w;
          all += w;
        }
        const alpha = o / all;
        // ImageData holds colors that aren't multiplied by their opacity.
        const k = alpha > 0 ? brightness / alpha : 0;
        data[p] = Math.sqrt(r / all) * k;
        data[p + 1] = Math.sqrt(g / all) * k;
        data[p + 2] = Math.sqrt(b / all) * k;
        data[p + 3] = alpha * 255;
      }
    }
    ctx.putImageData(image, 0, 0);
  }

  dispose(): void {
    this.image = null;
  }
}

export const create: LayerModule["create"] = (env) => (env.gl ? gl.create(env) : new Field2d(env as unknown as LayerEnv<P>));
