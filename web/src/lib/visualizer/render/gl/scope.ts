/**
 * A workshop for one layer, effect or scene: everything made here is freed together by `dispose()`, so a layer can't
 * leave anything behind on the graphics card. Layers get theirs as `env.gl`.
 */
import type { GlCaps, GlContext } from "./context";
import type { FragmentOptions } from "./glsl";
import type { Program } from "./program";
import { formatsOf, type GlTexture, type PingPong, type RenderTarget, type TargetOptions, type TextureFormat, type TextureOptions } from "./targets";

export interface ProgramOptions extends FragmentOptions {
  /** A vertex shader of its own (from `vertexSource`), instead of the full-screen triangle. */
  vertex?: string;
  /** Lines before the part of it that a person wrote (`headerLines` of `vertexSource`), for messages. */
  vertexLines?: number;
  /** Outputs of the vertex shader to keep (transform feedback). */
  varyings?: string[];
  /** For messages. */
  label?: string;
}

/** The scope was disposed while something was still loading. Nothing went wrong: whoever waited isn't needed any more. */
export class ScopeClosed extends Error {
  constructor() {
    super("closed");
    this.name = "ScopeClosed";
  }
}

/** Uploads and other work on textures happen on this unit; no sampler of ours uses it. */
const WORK_UNIT = 15;

export type ImageSource = HTMLCanvasElement | HTMLImageElement | HTMLVideoElement | ImageBitmap | OffscreenCanvas;

interface OwnTarget extends RenderTarget {
  color: WebGLRenderbuffer | null;
  depthBuffer: WebGLRenderbuffer | null;
}

export class GlScope {
  disposed = false;
  private readonly cleanups = new Map<object, () => void>();

  constructor(
    readonly context: GlContext,
    readonly label: string,
  ) {}

  get gl(): WebGL2RenderingContext {
    return this.context.gl;
  }
  get caps(): GlCaps {
    return this.context.caps;
  }

  /** Anything that has to be let go with the scope (transform feedback objects, buffers of your own). */
  keep<T extends object>(thing: T, free: () => void): T {
    this.context.live += 1;
    this.cleanups.set(thing, () => {
      this.context.live -= 1;
      if (!this.context.lost) free();
    });
    return thing;
  }

  /** Frees one thing before the rest. */
  free(thing: object | null | undefined): void {
    if (!thing) return;
    const cleanup = this.cleanups.get(thing);
    this.cleanups.delete(thing);
    cleanup?.();
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    // One by one through `free`: a target takes its texture with it.
    for (const thing of [...this.cleanups.keys()].reverse()) this.free(thing);
  }

  // Programs ---------------------------------------------------------------------------------------------------------

  /**
   * Compiles in the background. `body` defines `vec4 draw(vec2 uv)` (see glsl.ts) unless `raw`. Rejects with
   * `ShaderError` (lines of the body) or `ScopeClosed`.
   */
  async program(body: string, options: ProgramOptions = {}): Promise<Program> {
    const program = await this.context.programs.get(body, options);
    if (this.disposed) {
      this.context.programs.release(program);
      throw new ScopeClosed();
    }
    // Counted by the cache, which shares equal programs.
    this.cleanups.set({}, () => this.context.programs.release(program));
    return program;
  }

  // Textures ---------------------------------------------------------------------------------------------------------

  private hold(texture: GlTexture): void {
    const { gl } = this;
    gl.activeTexture(gl.TEXTURE0 + WORK_UNIT);
    gl.bindTexture(gl.TEXTURE_2D, texture.handle);
  }

  texture(options: TextureOptions, data: ArrayBufferView | null = null): GlTexture {
    const { gl } = this;
    const handle = gl.createTexture();
    const format = options.format ?? "rgba8";
    const texture: GlTexture = { handle, width: options.width, height: options.height, format };
    this.hold(texture);
    const linear = options.filter !== "nearest" && (!format.endsWith("32f") || this.caps.floatLinear);
    const wrap = options.wrap === "repeat" ? gl.REPEAT : options.wrap === "mirror" ? gl.MIRRORED_REPEAT : gl.CLAMP_TO_EDGE;
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, options.mipmaps ? gl.LINEAR_MIPMAP_LINEAR : linear ? gl.LINEAR : gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, linear ? gl.LINEAR : gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrap);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, wrap);
    this.store(texture, data);
    if (options.mipmaps) gl.generateMipmap(gl.TEXTURE_2D);
    return this.keep(texture, () => gl.deleteTexture(handle));
  }

  /** Allocates the texture on the work unit. */
  private store(texture: GlTexture, data: ArrayBufferView | null): void {
    const { gl } = this;
    const [internal, format, type] = formatsOf(gl)[texture.format];
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    // Float data may fill a half-float texture: the driver converts.
    gl.texImage2D(gl.TEXTURE_2D, 0, internal, texture.width, texture.height, 0, format, data instanceof Float32Array ? gl.FLOAT : type, data);
  }

  /** New content for a texture made with `texture()`. */
  upload(texture: GlTexture, data: ArrayBufferView): void {
    this.patch(texture, 0, 0, texture.width, texture.height, data);
  }

  /** New content for a part of it: a column of a history, a row of a table. `data` holds just that part. */
  patch(texture: GlTexture, x: number, y: number, width: number, height: number, data: ArrayBufferView): void {
    const { gl } = this;
    this.hold(texture);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    gl.texSubImage2D(gl.TEXTURE_2D, 0, x, y, width, height, formatOf(texture), data instanceof Float32Array ? gl.FLOAT : gl.UNSIGNED_BYTE, data);
  }

  /**
   * A picture as a texture, premultiplied, first row at v = 0 (v runs down: `picture(sampler, uv)` in GLSL turns it).
   * Larger than `maxSize` → made smaller first. With `into`, that texture is filled again (video, a layer's canvas).
   */
  image(source: ImageSource, options: { maxSize?: number; mipmaps?: boolean; wrap?: TextureOptions["wrap"]; into?: GlTexture | null } = {}): GlTexture {
    const { gl } = this;
    const { into } = options;
    let width = widthOf(source);
    let height = heightOf(source);
    const shrink = Math.min(1, Math.min(options.maxSize ?? Infinity, this.caps.maxTexture) / Math.max(width, height));
    let picture = source;
    if (shrink < 1) {
      width = Math.max(1, Math.round(width * shrink));
      height = Math.max(1, Math.round(height * shrink));
      picture = smaller(source, width, height);
    }
    const texture = into ?? this.texture({ width: 1, height: 1, wrap: options.wrap, mipmaps: options.mipmaps });
    this.hold(texture);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
    if (into && into.width === width && into.height === height) gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gl.RGBA, gl.UNSIGNED_BYTE, picture);
    else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, picture);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
    if (options.mipmaps) gl.generateMipmap(gl.TEXTURE_2D);
    texture.width = width;
    texture.height = height;
    return texture;
  }

  // Targets ----------------------------------------------------------------------------------------------------------

  /** Something to draw into. Without float support the format falls back to rgba8 (`target.texture.format` tells). */
  target(options: TargetOptions): RenderTarget {
    const { gl } = this;
    const texture = this.texture({ ...options, format: this.renderable(options.format ?? "rgba8") });
    const samples = Math.min(options.samples ?? 0, this.caps.maxSamples);
    const framebuffer = gl.createFramebuffer();
    const drawbuffer = samples > 0 ? gl.createFramebuffer() : framebuffer;
    const target: OwnTarget = {
      texture,
      framebuffer,
      drawbuffer,
      width: options.width,
      height: options.height,
      samples,
      depth: Boolean(options.depth),
      color: samples > 0 ? gl.createRenderbuffer() : null,
      depthBuffer: options.depth ? gl.createRenderbuffer() : null,
    };
    gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture.handle, 0);
    this.attach(target);
    this.clear(target);
    return this.keep(target, () => {
      gl.deleteFramebuffer(framebuffer);
      if (drawbuffer !== framebuffer) gl.deleteFramebuffer(drawbuffer);
      gl.deleteRenderbuffer(target.color);
      gl.deleteRenderbuffer(target.depthBuffer);
      this.free(texture);
    });
  }

  private attach(target: OwnTarget): void {
    const { gl } = this;
    const { color, depthBuffer, samples, width, height } = target;
    if (!color && !depthBuffer) return;
    gl.bindFramebuffer(gl.FRAMEBUFFER, target.drawbuffer);
    if (color) {
      gl.bindRenderbuffer(gl.RENDERBUFFER, color);
      gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, formatsOf(gl)[target.texture.format][0], width, height);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, color);
    }
    if (depthBuffer) {
      gl.bindRenderbuffer(gl.RENDERBUFFER, depthBuffer);
      gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.DEPTH_COMPONENT24, width, height);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, depthBuffer);
    }
  }

  private renderable(format: TextureFormat): TextureFormat {
    if (format === "rgba8" || format === "r8" || format === "rgb10a2") return format;
    if (format.endsWith("32f") && this.caps.float) return format;
    return this.caps.halfFloat ? (format.replace("32f", "16f") as TextureFormat) : "rgba8";
  }

  /** Another size for a target of this scope; its content is gone. */
  resize(target: RenderTarget, width: number, height: number): void {
    if (target.width === width && target.height === height) return;
    target.width = target.texture.width = width;
    target.height = target.texture.height = height;
    this.hold(target.texture);
    this.store(target.texture, null);
    this.attach(target as OwnTarget);
    this.clear(target);
  }

  /** Two targets that take turns: read what was, write what will be. */
  pingPong(options: TargetOptions): PingPong {
    let a = this.target(options);
    let b = this.target(options);
    return {
      get read() {
        return a;
      },
      get write() {
        return b;
      },
      swap() {
        const was = a;
        a = b;
        b = was;
      },
    };
  }

  /** Another size for both, with what they hold scaled to it: a simulation or an average over time goes on. */
  rescale(pair: PingPong, width: number, height: number): void {
    const { read, write } = pair;
    if (read.width === width && read.height === height) return;
    const { gl } = this;
    this.resize(write, width, height);
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, read.framebuffer);
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, write.framebuffer);
    gl.blitFramebuffer(0, 0, read.width, read.height, 0, 0, width, height, gl.COLOR_BUFFER_BIT, gl.LINEAR);
    pair.swap();
    this.resize(read, width, height);
  }

  bind(target: RenderTarget): void {
    const { gl } = this;
    gl.bindFramebuffer(gl.FRAMEBUFFER, target.drawbuffer);
    gl.viewport(0, 0, target.width, target.height);
  }

  clear(target: RenderTarget, r = 0, g = 0, b = 0, a = 0): void {
    const { gl } = this;
    this.bind(target);
    gl.clearColor(r, g, b, a);
    gl.clear(target.depth ? gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT : gl.COLOR_BUFFER_BIT);
  }

  /** After drawing into a multisampled target: makes its texture readable. */
  resolve(target: RenderTarget): void {
    if (target.samples === 0) return;
    const { gl } = this;
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, target.drawbuffer);
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, target.framebuffer);
    gl.blitFramebuffer(0, 0, target.width, target.height, 0, 0, target.width, target.height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
    gl.bindFramebuffer(gl.FRAMEBUFFER, target.drawbuffer);
  }

  /** Runs a full-screen program into a target (set its own uniforms first, after `program.use()`). */
  draw(program: Program, target: RenderTarget): void {
    this.bind(target);
    this.context.fill(program, target.width, target.height);
  }

  // Geometry ---------------------------------------------------------------------------------------------------------

  buffer(data: ArrayBufferView | number, options: { index?: boolean; dynamic?: boolean } = {}): WebGLBuffer {
    const { gl } = this;
    const handle = gl.createBuffer();
    const kind = options.index ? gl.ELEMENT_ARRAY_BUFFER : gl.ARRAY_BUFFER;
    // An index buffer binds to the current VAO; ours are filled outside of any.
    gl.bindVertexArray(null);
    gl.bindBuffer(kind, handle);
    const usage = options.dynamic ? gl.DYNAMIC_DRAW : gl.STATIC_DRAW;
    if (typeof data === "number") gl.bufferData(kind, data, usage);
    else gl.bufferData(kind, data, usage);
    gl.bindBuffer(kind, null);
    return this.keep(handle, () => gl.deleteBuffer(handle));
  }

  /** Attribute layout of floats; `divisor` 1 = one step per instance. */
  vao(attributes: { location: number; buffer: WebGLBuffer; size: number; stride?: number; offset?: number; divisor?: number }[], index?: WebGLBuffer): WebGLVertexArrayObject {
    const { gl } = this;
    const handle = gl.createVertexArray();
    gl.bindVertexArray(handle);
    for (const a of attributes) {
      gl.bindBuffer(gl.ARRAY_BUFFER, a.buffer);
      gl.enableVertexAttribArray(a.location);
      gl.vertexAttribPointer(a.location, a.size, gl.FLOAT, false, a.stride ?? 0, a.offset ?? 0);
      if (a.divisor) gl.vertexAttribDivisor(a.location, a.divisor);
    }
    if (index) gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, index);
    gl.bindVertexArray(null);
    gl.bindBuffer(gl.ARRAY_BUFFER, null);
    return this.keep(handle, () => gl.deleteVertexArray(handle));
  }
}

/** gl.RGBA, gl.RG, gl.RED: `upload` runs every frame and shouldn't build a table for it. */
const formatOf = ({ format }: GlTexture): number => (format.startsWith("rgba") ? 0x1908 : format.startsWith("rg") ? 0x8227 : 0x1903);

function widthOf(source: ImageSource): number {
  return ("naturalWidth" in source ? source.naturalWidth : "videoWidth" in source ? source.videoWidth : source.width) || 1;
}
function heightOf(source: ImageSource): number {
  return ("naturalHeight" in source ? source.naturalHeight : "videoHeight" in source ? source.videoHeight : source.height) || 1;
}

function smaller(source: ImageSource, width: number, height: number): HTMLCanvasElement {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (ctx) {
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(source, 0, 0, width, height);
  }
  return canvas;
}
