/**
 * A picture that fades instead of being wiped, as on an old tube: what was drawn stays and grows weaker. `Afterglow` is
 * for WebGL, `Afterglow2d` for a 2D canvas.
 */
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import type { PingPong, RenderTarget } from "../../render/gl/targets";
import type { Size } from "../../render/types";

const FADE = `
uniform sampler2D uBefore;
uniform float uKeep;
vec4 draw(vec2 uv) {
  // A small step down besides the fading, so that it really ends.
  return max(texture(uBefore, uv) * uKeep - 0.0004, 0.0);
}`;

/** Light that adds up beyond 1 turns paler, like a real screen's, instead of being cut off. */
const SHOW = `
uniform sampler2D uLight;
uniform float uGain;
vec4 draw(vec2 uv) {
  vec4 c = texture(uLight, uv) * uGain;
  float power = max(c.a, max(c.r, max(c.g, c.b)));
  if (power <= 0.0) return vec4(0.0);
  float a = 1.0 - exp(-power);
  vec3 hue = c.rgb / power;
  hue = mix(hue, vec3(1.0), 0.75 * smoothstep(1.0, 4.5, power));
  return vec4(hue * a, a);
}`;

/** How much is left after `dt` seconds. `amount` 0–1: from none to about four seconds. */
export function keepFor(amount: number, dt: number): number {
  return amount <= 0 ? 0 : Math.exp(-dt / (0.03 + 1.3 * amount * amount));
}

export class Afterglow {
  private buffers: PingPong | null = null;

  private constructor(
    private readonly scope: GlScope,
    private readonly fade: Program,
    private readonly show: Program,
  ) {}

  static async create(scope: GlScope): Promise<Afterglow> {
    const [fade, show] = await Promise.all([scope.program(FADE, { label: "fade" }), scope.program(SHOW, { label: "show" })]);
    return new Afterglow(scope, fade, show);
  }

  /** What is left of before, to draw onto. Call `finish` afterwards. */
  begin(width: number, height: number, keep: number): RenderTarget {
    const { scope } = this;
    this.buffers ??= scope.pingPong({ width, height, format: "rgba16f" });
    scope.rescale(this.buffers, width, height);
    const { read, write } = this.buffers;
    if (keep <= 0) scope.clear(write);
    else {
      this.fade.use().f("uKeep", keep).t("uBefore", read.texture);
      scope.draw(this.fade, write);
    }
    scope.bind(write);
    return write;
  }

  finish(target: RenderTarget, gain = 1): void {
    if (!this.buffers) return;
    this.buffers.swap();
    this.show.use().f("uGain", gain).t("uLight", this.buffers.read.texture);
    this.scope.draw(this.show, target);
  }

  /** Lets go of the buffers while there's no afterglow. */
  rest(): void {
    if (!this.buffers) return;
    this.scope.free(this.buffers.read);
    this.scope.free(this.buffers.write);
    this.buffers = null;
  }
}

export class Afterglow2d {
  private canvas: HTMLCanvasElement | null = null;
  private ctx: CanvasRenderingContext2D | null = null;

  begin(size: Size, keep: number): CanvasRenderingContext2D | null {
    this.canvas ??= document.createElement("canvas");
    this.ctx ??= this.canvas.getContext("2d");
    const { canvas, ctx } = this;
    if (!ctx) return null;
    const width = Math.max(1, Math.round(size.width));
    const height = Math.max(1, Math.round(size.height));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    } else if (keep <= 0) ctx.clearRect(0, 0, width, height);
    else {
      ctx.globalCompositeOperation = "destination-out";
      // Eight bits can't get below 1 / (1 - keep) steps: a slower fade would leave a grey veil for ever.
      ctx.globalAlpha = Math.max(0.045, 1 - keep);
      ctx.fillRect(0, 0, width, height);
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
    return ctx;
  }

  finish(to: CanvasRenderingContext2D): void {
    if (this.canvas) to.drawImage(this.canvas, 0, 0);
  }

  rest(): void {
    if (this.canvas) this.canvas.width = this.canvas.height = 0;
    this.canvas = this.ctx = null;
  }
}
