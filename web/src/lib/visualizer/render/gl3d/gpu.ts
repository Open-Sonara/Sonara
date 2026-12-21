/**
 * Meshes on the graphics card, drawn once or many times (instancing). Everything is made through the layer's scope and
 * freed with it. Attribute locations are fixed so that vertex shaders can say `layout(location = n)`:
 *   0 position (vec3), 1 normal (vec3), 2 uv (vec2), 3–6 per instance (vec4 each, as the layer fills them).
 */
import type { GlScope } from "../gl/scope";
import type { MeshData } from "./mesh";

export const LOCATION = { position: 0, normal: 1, uv: 2, instance: 3 } as const;

/** GLSL lines for the inputs above; `instances` = how many vec4 per instance (0–4). */
export function attributes(instances = 0): string {
  let out = "layout(location = 0) in vec3 aPosition;\nlayout(location = 1) in vec3 aNormal;\nlayout(location = 2) in vec2 aUv;\n";
  for (let i = 0; i < instances; i += 1) out += `layout(location = ${LOCATION.instance + i}) in vec4 aInstance${i};\n`;
  return out;
}

/** Values per instance, written by the layer into `data` and sent with `upload`. */
export class Instances {
  readonly data: Float32Array;
  readonly buffer: WebGLBuffer;
  count = 0;

  constructor(
    private readonly scope: GlScope,
    readonly max: number,
    /** vec4s per instance. */
    readonly width: number,
  ) {
    this.data = new Float32Array(Math.max(1, max) * width * 4);
    this.buffer = scope.buffer(this.data.byteLength, { dynamic: true });
  }

  /** Sends the first `count` instances. */
  upload(count: number): void {
    const { gl } = this.scope;
    this.count = Math.max(0, Math.min(this.max, Math.floor(count)));
    if (this.count === 0) return;
    gl.bindBuffer(gl.ARRAY_BUFFER, this.buffer);
    gl.bufferSubData(gl.ARRAY_BUFFER, 0, this.data, 0, this.count * this.width * 4);
    gl.bindBuffer(gl.ARRAY_BUFFER, null);
  }
}

export interface GpuMesh {
  vao: WebGLVertexArrayObject;
  count: number;
  /** gl.UNSIGNED_SHORT or gl.UNSIGNED_INT */
  indexType: number;
  vertices: number;
  free(): void;
}

/** One mesh with its buffers; with `instances` its per-instance values are part of the vertex array. */
export function uploadMesh(scope: GlScope, mesh: MeshData, instances: Instances | null = null): GpuMesh {
  const { gl } = scope;
  const position = scope.buffer(mesh.positions);
  const normal = scope.buffer(mesh.normals);
  const uv = scope.buffer(mesh.uvs);
  const index = scope.buffer(mesh.indices, { index: true });
  const layout = [
    { location: LOCATION.position, buffer: position, size: 3 },
    { location: LOCATION.normal, buffer: normal, size: 3 },
    { location: LOCATION.uv, buffer: uv, size: 2 },
  ];
  if (instances)
    for (let i = 0; i < instances.width; i += 1)
      layout.push({ location: LOCATION.instance + i, buffer: instances.buffer, size: 4, stride: instances.width * 16, offset: i * 16, divisor: 1 } as (typeof layout)[number]);
  const vao = scope.vao(layout, index);
  return {
    vao,
    count: mesh.indices.length,
    indexType: mesh.indices instanceof Uint32Array ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT,
    vertices: mesh.positions.length / 3,
    free() {
      for (const thing of [vao, position, normal, uv, index]) scope.free(thing);
    },
  };
}

/** Draws a mesh: `instances` > 0 draws that many copies. The program must be in use. */
export function drawMesh(gl: WebGL2RenderingContext, mesh: GpuMesh, instances = 0, mode: number = gl.TRIANGLES): void {
  gl.bindVertexArray(mesh.vao);
  if (instances > 0) gl.drawElementsInstanced(mode, mesh.count, mesh.indexType, 0, instances);
  else gl.drawElements(mode, mesh.count, mesh.indexType, 0);
  gl.bindVertexArray(null);
}

/**
 * Depth on, the back sides away (or not), no blending: what solid things want. `drawGl` gets a target with blending
 * off and depth off; the compositor resets everything afterwards.
 */
export function solid(gl: WebGL2RenderingContext, cull = true): void {
  gl.enable(gl.DEPTH_TEST);
  gl.depthFunc(gl.LEQUAL);
  gl.depthMask(true);
  if (cull) gl.enable(gl.CULL_FACE);
  else gl.disable(gl.CULL_FACE);
  gl.cullFace(gl.BACK);
  gl.disable(gl.BLEND);
}

/** Lights added on top, hidden behind solid things but not hiding each other. */
export function glowing(gl: WebGL2RenderingContext): void {
  gl.enable(gl.DEPTH_TEST);
  gl.depthFunc(gl.LEQUAL);
  gl.depthMask(false);
  gl.disable(gl.CULL_FACE);
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.ONE, gl.ONE);
}
