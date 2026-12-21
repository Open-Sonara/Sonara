/** The standard uniforms of a scene (glsl.ts, FRAME_BLOCK), written once per frame, with its palette as a texture. */
import type { UpdateContext } from "../types";
import type { GlScope } from "./scope";
import type { SharedTextures } from "./shared";
import type { GlTexture } from "./targets";

const VEC4S = 17;

export class SceneUniforms {
  readonly palette: GlTexture;
  private readonly buffer: WebGLBuffer;
  private readonly data = new Float32Array(VEC4S * 4);
  private readonly rgba = new Float32Array(4);
  private at = 0;
  private paletteVersion = -1;
  private frame = 0;

  constructor(
    private readonly scope: GlScope,
    private readonly seed: number,
  ) {
    const { gl } = scope;
    this.palette = scope.texture({ width: 256, height: 1, wrap: "repeat" }, new Uint8Array(256 * 4));
    const buffer = gl.createBuffer();
    this.buffer = scope.keep(buffer, () => gl.deleteBuffer(buffer));
    gl.bindBuffer(gl.UNIFORM_BUFFER, buffer);
    gl.bufferData(gl.UNIFORM_BUFFER, this.data.byteLength, gl.DYNAMIC_DRAW);
  }

  private put(x: number, y: number, z: number, w: number): void {
    const { data, at } = this;
    data[at] = x;
    data[at + 1] = y;
    data[at + 2] = z;
    data[at + 3] = w;
    this.at = at + 4;
  }

  write(ctx: UpdateContext, shared: SharedTextures, intensity: number): void {
    const { frame: f, palette, pointer } = ctx;
    const color = this.rgba;
    this.at = 0;
    this.put(ctx.time, ctx.dt, f.position, f.duration);
    this.put(f.bass, f.mid, f.treble, f.energy);
    this.put(f.beatPulse, f.beatPhase, f.onsetPulse, f.flux);
    this.put(f.centroid, f.balance, f.width, f.loudness === null ? 0 : Math.max(0, Math.min(1, (f.loudness + 40) / 34)));
    this.put(f.playing ? 1 : 0, f.bpm ?? 0, f.peak, this.seed);
    this.put(pointer.x, pointer.y, pointer.pressed ? 1 : 0, pointer.active ? 1 : 0);
    this.put(ctx.motion, ctx.quality.shaderSteps, intensity, ctx.size.ratio);
    this.put(palette.count, palette.turn, shared.artworkAspect, shared.hasArtwork ? 1 : 0);
    this.frame = (this.frame + 1) % 4096;
    this.put(this.frame, 0, 0, 0);
    for (let i = 0; i < 6; i += 1) {
      palette.ring((i % palette.count) / palette.count, color);
      this.put(color[0], color[1], color[2], 1);
    }
    const { background: b, text: t } = palette;
    this.put(b[0], b[1], b[2], b[3]);
    this.put(t[0], t[1], t[2], t[3]);
    const { gl } = this.scope;
    gl.bindBuffer(gl.UNIFORM_BUFFER, this.buffer);
    gl.bufferSubData(gl.UNIFORM_BUFFER, 0, this.data);
    if (this.paletteVersion === palette.lutVersion) return;
    this.paletteVersion = palette.lutVersion;
    this.scope.upload(this.palette, palette.lut());
  }

  /** Before anything of this scene is drawn. */
  bind(shared: SharedTextures): void {
    const { gl } = this.scope;
    gl.bindBufferBase(gl.UNIFORM_BUFFER, 0, this.buffer);
    shared.bind(this.palette);
  }
}
