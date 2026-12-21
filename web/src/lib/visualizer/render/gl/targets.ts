/** Textures and what can be drawn into. Made through a scope (scope.ts), which frees them. */
export type TextureFormat = "rgba8" | "rgb10a2" | "rgba16f" | "rgba32f" | "rg16f" | "rg32f" | "r8" | "r16f" | "r32f";

export interface GlTexture {
  handle: WebGLTexture;
  width: number;
  height: number;
  format: TextureFormat;
}

export interface RenderTarget {
  texture: GlTexture;
  framebuffer: WebGLFramebuffer;
  width: number;
  height: number;
  /** With multisampling: drawing goes here, `resolve` copies it into the texture. */
  samples: number;
  drawbuffer: WebGLFramebuffer;
  depth: boolean;
}

export interface TextureOptions {
  width: number;
  height: number;
  format?: TextureFormat;
  filter?: "linear" | "nearest";
  wrap?: "clamp" | "repeat" | "mirror";
  mipmaps?: boolean;
}

export interface TargetOptions extends TextureOptions {
  depth?: boolean;
  /** 0 = none; 4 is usual. */
  samples?: number;
}

/** Two targets that take turns: read the old state, write the new one. */
export interface PingPong {
  readonly read: RenderTarget;
  readonly write: RenderTarget;
  swap(): void;
}

export function formatsOf(gl: WebGL2RenderingContext): Record<TextureFormat, [internal: number, format: number, type: number]> {
  return {
    rgba8: [gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE],
    // Finer steps than rgba8 in the same space, for pictures without transparency that are drawn over and over.
    rgb10a2: [gl.RGB10_A2, gl.RGBA, gl.UNSIGNED_INT_2_10_10_10_REV],
    rgba16f: [gl.RGBA16F, gl.RGBA, gl.HALF_FLOAT],
    rgba32f: [gl.RGBA32F, gl.RGBA, gl.FLOAT],
    rg16f: [gl.RG16F, gl.RG, gl.HALF_FLOAT],
    rg32f: [gl.RG32F, gl.RG, gl.FLOAT],
    r8: [gl.R8, gl.RED, gl.UNSIGNED_BYTE],
    r16f: [gl.R16F, gl.RED, gl.HALF_FLOAT],
    r32f: [gl.R32F, gl.RED, gl.FLOAT],
  };
}

export const BYTES_PER_PIXEL: Record<TextureFormat, number> = { rgba8: 4, rgb10a2: 4, rgba16f: 8, rgba32f: 16, rg16f: 4, rg32f: 8, r8: 1, r16f: 2, r32f: 4 };
