/** A linked shader program with named uniforms. Texture uniforms get their unit when it's linked. */
import { FIRST_FREE_UNIT, SHARED_SAMPLERS } from "./glsl";
import type { GlTexture } from "./targets";

export interface ShaderLine {
  line: number;
  message: string;
}

/** Shader text the graphics driver refused. `lines` count in the person's own code. */
export class ShaderError extends Error {
  constructor(
    readonly lines: ShaderLine[],
    readonly label: string,
  ) {
    super(lines[0] ? `Line ${lines[0].line}: ${lines[0].message}` : "The shader couldn’t be compiled.");
    this.name = "ShaderError";
  }
}

/** Something can't be shown here for a reason people should read. Never put an exception's own text into it. */
export class Refusal extends Error {
  constructor(message: string) {
    super(message);
    this.name = "Refusal";
  }
}

interface Uniform {
  location: WebGLUniformLocation;
  /** For samplers. */
  unit: number;
}

export class Program {
  readonly usesAudio: boolean;
  private readonly uniforms = new Map<string, Uniform>();

  constructor(
    private readonly gl: WebGL2RenderingContext,
    readonly handle: WebGLProgram,
  ) {
    gl.useProgram(handle);
    const count = gl.getProgramParameter(handle, gl.ACTIVE_UNIFORMS) as number;
    let unit = FIRST_FREE_UNIT;
    let audio = false;
    for (let i = 0; i < count; i += 1) {
      const info = gl.getActiveUniform(handle, i);
      const location = info && gl.getUniformLocation(handle, info.name);
      if (!info || !location) continue;
      const name = info.name.replace(/\[0\]$/, "");
      const sampler = info.type === gl.SAMPLER_2D || info.type === gl.SAMPLER_3D || info.type === gl.SAMPLER_CUBE || info.type === gl.SAMPLER_2D_ARRAY;
      const fixed = (SHARED_SAMPLERS as Record<string, number>)[name];
      const at = sampler ? (fixed ?? unit) : -1;
      if (sampler) {
        if (fixed === undefined) unit += info.size;
        if (info.size === 1) gl.uniform1i(location, at);
        else gl.uniform1iv(location, Array.from({ length: info.size }, (_, k) => at + k));
      }
      if (name === "uAudio") audio = true;
      this.uniforms.set(name, { location, unit: at });
    }
    this.usesAudio = audio;
    const block = gl.getUniformBlockIndex(handle, "SonaraFrame");
    if (block !== gl.INVALID_INDEX) gl.uniformBlockBinding(handle, block, 0);
  }

  use(): this {
    this.gl.useProgram(this.handle);
    return this;
  }
  /** The texture unit of a sampler, or −1: for what `t` can't bind (3D textures, sampler objects). */
  unit(name: string): number {
    return this.uniforms.get(name)?.unit ?? -1;
  }
  has(name: string): boolean {
    return this.uniforms.has(name);
  }
  /** 1 to 4 floats. Names the shader doesn't use are ignored. */
  f(name: string, x: number, y?: number, z?: number, w?: number): this {
    const u = this.uniforms.get(name);
    if (!u) return this;
    if (w !== undefined) this.gl.uniform4f(u.location, x, y!, z!, w);
    else if (z !== undefined) this.gl.uniform3f(u.location, x, y!, z);
    else if (y !== undefined) this.gl.uniform2f(u.location, x, y);
    else this.gl.uniform1f(u.location, x);
    return this;
  }
  i(name: string, x: number): this {
    const u = this.uniforms.get(name);
    if (u) this.gl.uniform1i(u.location, x);
    return this;
  }
  /** Two whole numbers. */
  i2(name: string, x: number, y: number): this {
    const u = this.uniforms.get(name);
    if (u) this.gl.uniform2i(u.location, x, y);
    return this;
  }
  /** An array of vectors with `size` numbers each. */
  v(name: string, values: Float32Array, size: 1 | 2 | 3 | 4): this {
    const u = this.uniforms.get(name);
    if (!u) return this;
    if (size === 4) this.gl.uniform4fv(u.location, values);
    else if (size === 3) this.gl.uniform3fv(u.location, values);
    else if (size === 2) this.gl.uniform2fv(u.location, values);
    else this.gl.uniform1fv(u.location, values);
    return this;
  }
  /** A 3×3 or 4×4 matrix, column by column. */
  m(name: string, values: Float32Array): this {
    const u = this.uniforms.get(name);
    if (!u) return this;
    if (values.length === 16) this.gl.uniformMatrix4fv(u.location, false, values);
    else this.gl.uniformMatrix3fv(u.location, false, values);
    return this;
  }
  /** Puts a texture on this sampler's unit. */
  t(name: string, texture: GlTexture | null): this {
    const u = this.uniforms.get(name);
    if (!u || u.unit < 0) return this;
    this.gl.activeTexture(this.gl.TEXTURE0 + u.unit);
    this.gl.bindTexture(this.gl.TEXTURE_2D, texture ? texture.handle : null);
    return this;
  }
}
