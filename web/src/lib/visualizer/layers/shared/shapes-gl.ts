/** Draws the lists of shapes.ts with WebGL 2: one call per list, soft edges worked out in the shader. */
import { vertexSource } from "../../render/gl/glsl";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import { BOX, POINT, type Boxes, type BoxLook, type Floor, type LineLook, type Path } from "./shapes";

/** Pixels to clip space, and the mirror image in the floor (uFloor: y, strength, depth; strength 0 = the picture itself). */
const PLACE = `
uniform vec2 uSize;
uniform vec3 uFloor;
out float vSeen;
vec4 place(vec2 p) {
  vSeen = 1.0;
  if (uFloor.y > 0.0) {
    float above = uFloor.x - p.y;
    p.y = uFloor.x + above;
    vSeen = uFloor.y * (1.0 - above / uFloor.z);
  }
  return vec4(p.x / uSize.x * 2.0 - 1.0, 1.0 - p.y / uSize.y * 2.0, 0.0, 1.0);
}
`;
const COLOR = `
uniform sampler2D uColors;
vec3 colorAt(float t) { return texture(uColors, vec2(clamp(t, 0.0, 1.0) * 0.996 + 0.002, 0.5)).rgb; }
float opacityAt(float t) { return texture(uColors, vec2(clamp(t, 0.0, 1.0) * 0.996 + 0.002, 0.5)).a; }
`;

const BOX_VERTEX = `
layout(location = 0) in vec4 aFoot;
layout(location = 1) in vec4 aBody;
layout(location = 2) in vec2 aLook;
out vec2 vAt;
flat out vec4 vBody;
flat out vec2 vLook;
void main() {
  vec2 corner = vec2(gl_VertexID & 1, gl_VertexID >> 1);
  vec2 across = vec2(-aFoot.w, aFoot.z);
  vAt = vec2(mix(-aBody.x - 1.0, aBody.x + 1.0, corner.x), mix(aBody.y - 1.0, aBody.z + 1.0, corner.y));
  vBody = aBody;
  vLook = aLook;
  gl_Position = place(aFoot.xy + across * vAt.x + aFoot.zw * vAt.y);
}`;

const BOX_FRAGMENT = `
in vec2 vAt;
in float vSeen;
flat in vec4 vBody;
flat in vec2 vLook;
uniform vec4 uBar;    // full length, by height, fade, -
uniform vec2 uBlock;  // pitch, gap
uniform vec4 uAccent;
out vec4 fragColor;
float box(vec2 p, vec2 b, float r) { vec2 q = abs(p) - b + r; return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r; }
void main() {
  float from = vBody.y, to = vBody.z;
  float r = abs(vBody.w);
  if (uBlock.x > 0.0) {
    float cell = floor(abs(vAt.y) / uBlock.x);
    from = cell * uBlock.x;
    to = from + uBlock.x - uBlock.y;
    r = min(r, (to - from) * 0.5);
    if (vAt.y < 0.0) { float a = from; from = -to; to = -a; }
    if (from < vBody.y - 1.5 || to > vBody.z + 1.5) discard;
  } else if (vBody.w < 0.0 && vAt.y < (from + to) * 0.5) r = 0.0;
  float d = box(vec2(vAt.x, vAt.y - (from + to) * 0.5), vec2(vBody.x, (to - from) * 0.5), min(r, min(vBody.x, (to - from) * 0.5)));
  float seen = clamp(0.5 - d, 0.0, 1.0) * vLook.y * max(vSeen, 0.0);
  if (seen <= 0.0) discard;
  float high = clamp(abs(vAt.y) / uBar.x, 0.0, 1.0);
  float t = uBar.y > 0.5 ? high : vLook.x;
  vec4 c = vLook.x < -0.5 ? uAccent : vec4(colorAt(t), opacityAt(t));
  seen *= c.a * mix(1.0, vLook.x < -0.5 ? 1.0 : high, uBar.z);
  fragColor = vec4(c.rgb * seen, seen);
}`;

const LINE_VERTEX = `
layout(location = 0) in vec2 aFrom;
layout(location = 1) in vec3 aFromLook;
layout(location = 2) in vec2 aTo;
layout(location = 3) in vec3 aToLook;
uniform vec4 uLine;   // half width, glow, reach, by height
out vec2 vAt;
flat out float vLength;
flat out vec3 vA;
flat out vec3 vB;
void main() {
  vec2 way = aTo - aFrom;
  float l = length(way);
  vec2 along = l > 0.0001 ? way / l : vec2(1.0, 0.0);
  float wide = uLine.x + 1.0 + (uLine.y > 0.0 ? uLine.z * 2.2 : 0.0);
  vec2 corner = vec2(gl_VertexID & 1, gl_VertexID >> 1);
  vAt = vec2(mix(-wide, l + wide, corner.x), mix(-wide, wide, corner.y));
  vLength = l;
  vA = aFromLook;
  vB = aToLook;
  gl_Position = place(aFrom + along * vAt.x + vec2(-along.y, along.x) * vAt.y);
}`;

const LINE_FRAGMENT = `
in vec2 vAt;
in float vSeen;
flat in float vLength;
flat in vec3 vA;
flat in vec3 vB;
uniform vec4 uLine;
uniform float uAlpha;
uniform vec4 uAccent; // instead of the gradient when its alpha isn't 0
out vec4 fragColor;
void main() {
  float t = vLength > 0.0001 ? clamp(vAt.x / vLength, 0.0, 1.0) : 0.0;
  float d = length(vec2(vAt.x - t * vLength, vAt.y));
  vec3 look = mix(vA, vB, t);
  float light = clamp(uLine.x + 0.5 - d, 0.0, 1.0);
  // Falls off fast near the line and ends for good at the edge of the quad.
  float out_ = max(d - uLine.x, 0.0) / max(uLine.z, 0.001);
  light = max(light, uLine.y * 0.55 * exp(-out_ * 1.9) * clamp((2.2 - out_) * 1.2, 0.0, 1.0));
  float at = uLine.w > 0.5 ? look.y : look.x;
  light *= look.z * uAlpha * max(vSeen, 0.0) * (uAccent.a > 0.0 ? uAccent.a : opacityAt(at));
  fragColor = vec4((uAccent.a > 0.0 ? uAccent.rgb : colorAt(at)) * light, light);
}`;

/**
 * An electron beam: a soft dot that runs along the line. How bright a place gets is the time the dot spends there, so
 * it's worked out for each piece as a whole (a Gaussian integrated along it) and pieces add up without knots.
 */
const BEAM_FRAGMENT = `
in vec2 vAt;
in float vSeen;
flat in float vLength;
flat in vec3 vA;
flat in vec3 vB;
uniform vec4 uLine;
uniform float uAlpha;
out vec4 fragColor;
float erf(float x) { float a = abs(x); float t = 1.0 / (1.0 + 0.47047 * a); float y = 1.0 - (0.3480242 - (0.0958798 - 0.7478556 * t) * t) * t * exp(-a * a); return x < 0.0 ? -y : y; }
/** Light of a dot of this size (standard deviation, px) that moves along the piece in one unit of time. */
float beam(float size) {
  float k = 0.70710678 / size;
  float side = exp(-vAt.y * vAt.y * k * k);
  if (vLength < 0.05) return side * exp(-vAt.x * vAt.x * k * k) / size;
  return side * 0.5 * 2.5066 * (erf(vAt.x * k) - erf((vAt.x - vLength) * k)) / vLength;
}
void main() {
  float t = vLength > 0.0001 ? clamp(vAt.x / vLength, 0.0, 1.0) : 0.0;
  vec3 look = mix(vA, vB, t);
  float light = beam(max(uLine.x * 0.6, 0.6));
  if (uLine.y > 0.0) light += uLine.y * 0.35 * beam(max(uLine.z * 0.55, 1.0)) * uLine.x / uLine.z;
  float at = uLine.w > 0.5 ? look.y : look.x;
  light *= look.z * uAlpha * max(vSeen, 0.0);
  fragColor = vec4(colorAt(at) * light, light);
}`;

const FILL_VERTEX = `
layout(location = 0) in vec2 aAt;
layout(location = 1) in vec3 aLook;
out vec3 vLook;
void main() { vLook = aLook; gl_Position = place(aAt); }`;

const FILL_FRAGMENT = `
in vec3 vLook;
in float vSeen;
uniform vec4 uFill;   // alpha, fade, by height, -
out vec4 fragColor;
void main() {
  float at = uFill.z > 0.5 ? vLook.y : vLook.x;
  float light = uFill.x * mix(1.0, vLook.y, uFill.y) * vLook.z * opacityAt(at) * max(vSeen, 0.0);
  fragColor = vec4(colorAt(at) * light, light);
}`;

/** What is on the graphics card for one list: grows when the list does. */
interface Batch {
  buffer: WebGLBuffer;
  vao: WebGLVertexArrayObject;
  floats: number;
}

type Layout = (buffer: WebGLBuffer) => Parameters<GlScope["vao"]>[0];
const F = 4;
const BOX_LAYOUT: Layout = (buffer) => [
  { location: 0, buffer, size: 4, stride: BOX * F, offset: 0, divisor: 1 },
  { location: 1, buffer, size: 4, stride: BOX * F, offset: 4 * F, divisor: 1 },
  { location: 2, buffer, size: 2, stride: BOX * F, offset: 8 * F, divisor: 1 },
];
/** Each piece reads two neighbors of the same list. */
const PIECE_LAYOUT: Layout = (buffer) => [
  { location: 0, buffer, size: 2, stride: POINT * F, offset: 0, divisor: 1 },
  { location: 1, buffer, size: 3, stride: POINT * F, offset: 2 * F, divisor: 1 },
  { location: 2, buffer, size: 2, stride: POINT * F, offset: POINT * F, divisor: 1 },
  { location: 3, buffer, size: 3, stride: POINT * F, offset: (POINT + 2) * F, divisor: 1 },
];
const STRIP_LAYOUT: Layout = (buffer) => [
  { location: 0, buffer, size: 2, stride: POINT * F, offset: 0 },
  { location: 1, buffer, size: 3, stride: POINT * F, offset: 2 * F },
];

type Shape = "boxes" | "lines" | "beam" | "fills";
const SOURCES: Record<Shape, [vertex: string, fragment: string]> = {
  boxes: [BOX_VERTEX, BOX_FRAGMENT],
  lines: [LINE_VERTEX, LINE_FRAGMENT],
  beam: [LINE_VERTEX, BEAM_FRAGMENT],
  fills: [FILL_VERTEX, FILL_FRAGMENT],
};

export class GlShapes {
  private readonly batches = new Map<object, Batch>();
  private readonly colors: GlTexture;
  private colorsVersion = -1;
  private accent: Float32Array | null = null;
  private width = 1;
  private height = 1;
  private floor: Floor | null = null;

  private constructor(
    private readonly scope: GlScope,
    private readonly programs: Partial<Record<Shape, Program>>,
  ) {
    this.colors = scope.texture({ width: 256, height: 1 }, new Uint8Array(1024));
  }

  static async create(scope: GlScope, shapes: readonly Shape[]): Promise<GlShapes> {
    const made = await Promise.all(shapes.map((name) => scope.program(COLOR + SOURCES[name][1], { raw: true, vertex: vertexSource(PLACE + SOURCES[name][0]).source, label: name })));
    return new GlShapes(scope, Object.fromEntries(shapes.map((name, i) => [name, made[i]])));
  }

  /** 256 colors (RGBA, not premultiplied) and the accent for boxes. Uploaded only when `version` changes. */
  setColors(data: Uint8Array, version: number, accent: Float32Array | null = null): void {
    this.accent = accent;
    if (version === this.colorsVersion) return;
    this.colorsVersion = version;
    this.scope.upload(this.colors, data);
  }

  /** `floor`: draws the mirror image in it instead of the picture. */
  begin(target: RenderTarget, floor: Floor | null = null): void {
    this.width = target.width;
    this.height = target.height;
    this.floor = floor && floor.strength > 0 ? floor : null;
    this.scope.gl.enable(this.scope.gl.BLEND);
  }

  end(): void {
    const { gl } = this.scope;
    gl.blendEquation(gl.FUNC_ADD);
    gl.disable(gl.BLEND);
    gl.bindVertexArray(null);
  }

  boxes(boxes: Boxes, look: BoxLook): void {
    if (!boxes.count) return;
    const { gl } = this.scope;
    const program = this.use("boxes");
    const { accent } = this;
    program.f("uBar", Math.max(1, look.full), look.byHeight ? 1 : 0, look.fade, 0).f("uBlock", look.block, look.gap);
    program.f("uAccent", accent?.[0] ?? 1, accent?.[1] ?? 1, accent?.[2] ?? 1, accent?.[3] ?? 1);
    gl.blendEquation(gl.FUNC_ADD);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    this.fill(boxes, boxes.data, boxes.count * BOX, BOX_LAYOUT);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, boxes.count);
  }

  /** One even line: where pieces meet or cross, the brighter one counts. */
  line(path: Path, look: LineLook): void {
    const { gl } = this.scope;
    gl.blendEquation(gl.MAX);
    this.pieces("lines", path, look);
  }

  /** A beam: light adds up, and is brighter where the line moves slowly. `width` is its size. */
  beam(path: Path, look: LineLook): void {
    const { gl } = this.scope;
    gl.blendEquation(gl.FUNC_ADD);
    gl.blendFunc(gl.ONE, gl.ONE);
    this.pieces("beam", path, look);
  }

  private pieces(shape: "lines" | "beam", path: Path, look: LineLook): void {
    if (path.count < 2) return;
    const { gl } = this.scope;
    const program = this.use(shape);
    program.f("uLine", Math.max(0.5, look.width / 2), look.glow, Math.max(0.01, look.reach), look.byHeight ? 1 : 0).f("uAlpha", look.alpha);
    const accent = look.accent ? this.accent : null;
    program.f("uAccent", accent?.[0] ?? 0, accent?.[1] ?? 0, accent?.[2] ?? 0, accent?.[3] ?? 0);
    this.fill(path, path.data, path.count * POINT, PIECE_LAYOUT);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, path.count - 1);
  }

  /** The surface between two lines: a path whose points alternate between them. `fade`: transparent where height is 0. */
  area(strip: Path, alpha: number, fade: number, byHeight: boolean): void {
    if (strip.count < 4) return;
    const { gl } = this.scope;
    this.use("fills").f("uFill", alpha, fade, byHeight ? 1 : 0, 0);
    gl.blendEquation(gl.FUNC_ADD);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    this.fill(strip, strip.data, strip.count * POINT, STRIP_LAYOUT);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, strip.count);
  }

  private use(shape: Shape): Program {
    const program = this.programs[shape];
    if (!program) throw new Error(`${shape} wasn’t asked for`);
    const { floor } = this;
    return program
      .use()
      .f("uSize", this.width, this.height)
      .f("uFloor", floor?.y ?? 0, floor?.strength ?? 0, Math.max(1, floor?.depth ?? 1))
      .t("uColors", this.colors);
  }

  /** Puts the numbers into the list's own buffer and binds its layout. */
  private fill(list: object, data: Float32Array, used: number, layout: Layout): void {
    const { scope } = this;
    const { gl } = scope;
    let batch = this.batches.get(list);
    if (!batch || batch.floats < data.length) {
      if (batch) {
        scope.free(batch.vao);
        scope.free(batch.buffer);
      }
      const buffer = scope.buffer(data.length * F, { dynamic: true });
      batch = { buffer, vao: scope.vao(layout(buffer)), floats: data.length };
      this.batches.set(list, batch);
    }
    gl.bindBuffer(gl.ARRAY_BUFFER, batch.buffer);
    gl.bufferSubData(gl.ARRAY_BUFFER, 0, data, 0, used);
    gl.bindBuffer(gl.ARRAY_BUFFER, null);
    gl.bindVertexArray(batch.vao);
  }
}
