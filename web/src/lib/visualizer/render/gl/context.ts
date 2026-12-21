/** One WebGL 2 context with what all of its layers share: programs, a pool of targets, sound and cover textures. */
import { isSoftware, rendererOf } from "../capabilities";
import { TargetPool } from "./pool";
import type { Program } from "./program";
import { ProgramCache } from "./programs";
import { GlScope } from "./scope";
import { SharedTextures } from "./shared";
import { GpuTimer } from "./timer";

export interface GlCaps {
  maxTexture: number;
  maxSamples: number;
  /** Can draw into half-float and float textures; can filter float ones. */
  halfFloat: boolean;
  float: boolean;
  floatLinear: boolean;
  /** Tells when a program is ready without waiting for it. */
  parallelCompile: boolean;
  renderer: string | null;
  software: boolean;
}

export class GlContext {
  /** GL objects that exist right now. 0 after `dispose()`: a test holds every preset to it. */
  live = 0;
  /** Nothing can be drawn or freed any more. */
  lost = false;
  readonly caps: GlCaps;
  readonly programs: ProgramCache;
  readonly pool: TargetPool;
  readonly shared: SharedTextures;
  readonly timer: GpuTimer;
  private readonly own: GlScope;
  private readonly empty: WebGLVertexArrayObject;

  private constructor(readonly gl: WebGL2RenderingContext) {
    const float = Boolean(gl.getExtension("EXT_color_buffer_float"));
    const halfFloat = float || Boolean(gl.getExtension("EXT_color_buffer_half_float"));
    const renderer = rendererOf(gl);
    const samples = gl.getInternalformatParameter(gl.RENDERBUFFER, halfFloat ? gl.RGBA16F : gl.RGBA8, gl.SAMPLES) as Int32Array | null;
    this.caps = {
      maxTexture: gl.getParameter(gl.MAX_TEXTURE_SIZE) as number,
      maxSamples: Math.min(8, samples?.[0] ?? 0),
      halfFloat,
      float,
      floatLinear: Boolean(gl.getExtension("OES_texture_float_linear")),
      parallelCompile: Boolean(gl.getExtension("KHR_parallel_shader_compile")),
      renderer,
      software: isSoftware(renderer),
    };
    this.programs = new ProgramCache(this);
    this.own = new GlScope(this, "shared");
    this.pool = new TargetPool(this);
    this.shared = new SharedTextures(this.own);
    this.timer = new GpuTimer(gl);
    this.empty = this.own.vao([]);
    this.reset();
  }

  /** Null when the browser gives no context. */
  static open(canvas: HTMLCanvasElement): GlContext | null {
    const gl = canvas.getContext("webgl2", { alpha: true, premultipliedAlpha: true, antialias: false, depth: false, stencil: false, powerPreference: "high-performance" });
    return gl && !gl.isContextLost() ? new GlContext(gl) : null;
  }

  scope(label: string): GlScope {
    return new GlScope(this, label);
  }

  /** The state every layer finds: nothing on, nothing masked. */
  reset(): void {
    const { gl } = this;
    gl.disable(gl.BLEND);
    gl.disable(gl.DEPTH_TEST);
    gl.disable(gl.CULL_FACE);
    gl.disable(gl.SCISSOR_TEST);
    gl.disable(gl.STENCIL_TEST);
    gl.depthMask(true);
    gl.colorMask(true, true, true, true);
    gl.bindVertexArray(this.empty);
  }

  /** The full-screen triangle with a program, into what is bound. */
  fill(program: Program, width: number, height: number): void {
    const { gl } = this;
    program.use().f("uResolution", width, height);
    gl.bindVertexArray(this.empty);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  dispose(): void {
    const { lost } = this;
    this.timer.dispose(lost);
    this.pool.dispose();
    this.own.dispose();
    this.programs.dispose();
    if (lost) return;
    this.gl.bindVertexArray(null);
    this.lost = true;
    // Browsers allow about 16 contexts per page and collect forgotten ones late: give it back now.
    this.gl.getExtension("WEBGL_lose_context")?.loseContext();
  }
}
