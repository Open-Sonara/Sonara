/** The cover with WebGL: flat pieces in space, each drawn only as large as it is. */
import { vertexSource } from "../../render/gl/glsl";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import type { LayerEnv } from "../../render/types";
import { Covers, softCover } from "../shared/cover";
import { ease } from "../shared/ink";
import { planeMatrix, type PlaneAt } from "../shared/plane";
import { ARM, PEEK, PIVOT } from "./shape";
import type { PARAMS } from "./spec";
import { RING, type ArtworkState } from "./state";

/** One quad on the plane: middle and half size in halves of the cover. */
const QUAD = `
out vec2 vUv;
out vec2 vAt;
uniform mat4 uView;
uniform vec4 uQuad;
uniform float uMirror, uFloor, uDepth;
void main() {
  vAt = uQuad.xy + uQuad.zw * (vec2(float(gl_VertexID & 1), float(gl_VertexID >> 1)) * 2.0 - 1.0);
  vec2 p = vAt;
  if (uMirror > 0.5) p.y = 2.0 * uFloor - p.y;
  vUv = vec2(0.0);
  gl_Position = uView * vec4(p, uDepth, 1.0);
}`;

const SHAPES = `
float box(vec2 p, float r) { vec2 q = abs(p) - 1.0 + r; return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r; }
float cover(float d) { return clamp(0.5 - d / max(fwidth(d), 1e-5), 0.0, 1.0); }
vec4 sampled(sampler2D s, vec2 p) { return texture(s, vec2(p.x, -p.y) * 0.5 + 0.5, -0.4); }
`;

const HALO_HEAD = `
in vec2 vAt;
uniform sampler2D uSoftA, uSoftB;
uniform float uMix, uRound, uGlow, uReach, uShade;
uniform vec2 uShadeAt;
uniform vec4 uWideness;
${SHAPES}`;
/** Light around the cover in its own colors, and its shadow. */
const HALO = `
vec3 lightOf(vec2 p) { return mix(sampled(uSoftA, p), sampled(uSoftB, p), uMix).rgb; }
vec4 draw(vec2 uv) {
  float d = max(0.0, box(vAt, uRound));
  // The colors of the nearest edge, further out more and more of the whole.
  vec2 near = clamp(vAt, -1.0, 1.0) * mix(0.86, 0.45, smoothstep(0.0, uReach, d));
  vec3 c = lightOf(near);
  float grey = luma(c);
  c = max(mix(vec3(grey), c, 1.5), 0.0);
  c *= 0.62 / max(0.28, max(c.r, max(c.g, c.b)));
  float t = clamp(d / uReach, 0.0, 1.0);
  float g = pow(1.0 - t, 2.6) * uGlow;
  float s = uShade * (1.0 - smoothstep(0.0, 0.42, box(vAt - uShadeAt, max(uRound, 0.12)) + 0.1));
  g += grain() * 0.012 * step(0.002, g);
  return vec4(c * g, clamp(g * 0.45 + s, 0.0, 1.0));
}`;

/** The cover in n × n pieces; each may rise, and turn over to the next cover. */
const TILES = `
out vec2 vUv;
out vec2 vAt;
out vec2 vTile;
flat out float vNew;
flat out float vLight;
flat out float vRise;
uniform mat4 uView;
uniform float uSide, uLift, uGap, uTurnOver, uMirror, uFloor, uShift, uGrow;
uniform vec4 uBands[8];
void main() {
  float id = float(gl_InstanceID);
  vec2 cell = vec2(mod(id, uSide), floor(id / uSide));
  vec2 middle = (cell + 0.5) / uSide * 2.0 - 1.0;
  vec2 corner = vec2(float(gl_VertexID & 1), float(gl_VertexID >> 1)) * 2.0 - 1.0;
  // A little larger than it is, for soft edges.
  corner *= 1.0 + uGrow * uSide;
  vTile = corner;
  // Low sounds in the middle, high ones towards the corners, a little mixed up.
  float away = clamp(length(middle) / 1.25 + (hash(cell + 3.0) - 0.5) * 0.35, 0.0, 0.97);
  int band = int(away * 26.0);
  float level = uBands[band >> 2][band & 3];
  vRise = level * level * uLift;
  float start = (cell.x + cell.y) / max(1.0, 2.0 * uSide - 2.0) * 0.45 + hash(cell + 11.0) * 0.12;
  float t = uSide > 1.5 ? clamp((uTurnOver * 1.6 - start) / 1.0, 0.0, 1.0) : uTurnOver;
  float a = t * t * (3.0 - 2.0 * t) * PI;
  vNew = step(PI * 0.5, a);
  float facing = vNew > 0.5 ? a - PI : a;
  vLight = 1.0 - 0.45 * abs(sin(a));
  vec2 half_ = corner / uSide * (1.0 - uGap);
  vec3 p = vec3(middle.x + half_.x * cos(facing), middle.y + half_.y, half_.x * sin(facing) + vRise * 0.9 + sin(a) * 0.12);
  vAt = middle + half_;
  p.x += uShift;
  if (uMirror > 0.5) p.y = 2.0 * uFloor - p.y;
  vUv = vec2(0.0);
  gl_Position = uView * vec4(p, 1.0);
}`;
const CARD_HEAD = `
in vec2 vAt;
in vec2 vTile;
flat in float vNew;
flat in float vLight;
flat in float vRise;
uniform sampler2D uCoverA, uCoverB;
uniform float uMix, uRound, uTileRound, uSpin, uSheen, uAlpha, uFade, uDim;
${SHAPES}`;
const CARD = `
vec4 draw(vec2 uv) {
  vec2 p = turned(-uSpin) * vAt;
  vec4 c = mix(sampled(uCoverA, p), sampled(uCoverB, p), max(uMix, vNew));
  float shape = cover(box(vAt, uRound));
  if (uTileRound > 0.0) shape *= cover(box(vTile, uTileRound));
  // A sheet of light that moves as the cover sways, and a fine bright upper edge.
  float band = dot(vAt, vec2(0.78, 0.62)) - uSheen;
  c.rgb += c.a * (0.075 * exp(-band * band * 5.0) + 0.04 * smoothstep(-1.0, 1.0, vAt.y));
  float rim = uDim > 0.5 ? box(vTile, uTileRound) : box(vAt, uRound);
  float px = max(fwidth(rim), 1e-5);
  float top = uDim > 0.5 ? vTile.y * (0.4 + 2.0 * vRise) : vAt.y;
  c.rgb += c.a * 0.16 * (1.0 - smoothstep(0.4, 2.2, abs(rim / px + 1.6))) * smoothstep(-0.4, 1.0, top);
  c.rgb *= vLight * mix(1.0, 0.8 + 0.8 * vRise, uDim);
  float seen = uAlpha * shape;
  if (uFade > 0.0) seen *= uFade * pow(clamp(1.0 - (vAt.y + 1.0) / 1.3, 0.0, 1.0), 1.7);
  return min(c, vec4(c.a)) * seen;
}`;

const DISC_HEAD = `
in vec2 vAt;
uniform sampler2D uCoverA, uCoverB;
uniform float uMix, uSpin, uLabel, uFade, uAlpha, uCompact, uShine;
uniform vec4 uDiscColor;
uniform vec3 uLampA, uLampB;
${SHAPES}
vec4 face(vec2 p) { return mix(sampled(uCoverA, p), sampled(uCoverB, p), uMix); }
/** How strongly concentric grooves at this angle throw the light of a lamp at the viewer: two wedges. */
float wedge(float a, float lamp, float sharp) { return pow(abs(cos(a - lamp)), sharp); }
/** Grooves aren't alike: some places are louder. */
float groove(float r, float px) {
  float fine = (hash1(floor(r * 210.0)) - 0.5) * clamp(1.4 - px * 260.0, 0.0, 1.0);
  float loud = noise(vec2(r * 34.0, 3.0)) * 0.7 + noise(vec2(r * 9.0, 8.0)) * 0.6;
  return loud * 0.8 + fine * 0.75;
}
`;
const DISC = `
vec4 vinyl(vec2 p, vec2 q, float r, float a, float px) {
  // Records are never quite flat: the light trembles as they turn.
  float bend = 0.05 * sin(atan(q.y, q.x) + r * 5.0) + 0.02 * sin(atan(q.y, q.x) * 3.0 + 1.0);
  float g = groove(r, px);
  float smoothed = max(smoothstep(0.945, 0.96, r), 1.0 - smoothstep(uLabel + 0.045, uLabel + 0.075, r));
  g = mix(g, 0.35, smoothed);
  // The quiet lines between songs.
  for (float i = 1.0; i < 5.0; i += 1.0) g *= 1.0 - 0.75 * (1.0 - smoothstep(0.0, 0.004 + px, abs(r - mix(uLabel + 0.09, 0.94, (i + 0.35 * sin(i * 7.3 + uSeed * 40.0)) / 5.0))));
  float wa = wedge(a + bend, 0.92, 26.0) + 0.22 * wedge(a + bend, 0.92, 5.0);
  float wb = wedge(a + bend * 1.4, 2.72, 40.0) * 0.8 + 0.2 * wedge(a + bend, 2.72, 7.0);
  vec3 c = uDiscColor.rgb * (0.72 + 0.5 * g);
  c += uLampA * wa * (0.05 + 0.4 * g) + uLampB * wb * (0.03 + 0.26 * g);
  c += 0.02 * (0.5 + 0.5 * p.y);
  // The bead along the rim catches the light all the way round.
  float rim = exp(-pow((r - 0.984) / 0.007, 2.0));
  c += rim * (0.07 + 0.5 * wa + 0.25 * wb);
  float hub = smoothstep(uLabel, uLabel + 0.004, r);
  vec4 paper = face(q / uLabel);
  vec3 l = paper.rgb + uDiscColor.rgb * (1.0 - paper.a);
  l *= 0.93 + 0.1 * p.y / uLabel;
  l *= 1.0 - 0.3 * smoothstep(uLabel - 0.012, uLabel, r);
  // On a picture disc the grooves run over the picture.
  l += step(0.7, uLabel) * (uLampA * wa * (0.03 + 0.16 * g) + uLampB * wb * (0.02 + 0.1 * g));
  c = mix(l, c, hub);
  float pin = cover(r - 0.026);
  c = mix(c, vec3(0.04), pin);
  c = mix(c, vec3(0.62 + 0.3 * dot(p, vec2(12.0, 22.0))), cover(r - 0.02));
  return vec4(c, uDiscColor.a);
}
vec4 cd(vec2 p, vec2 q, float r, float a, float px) {
  vec4 print = face(q);
  vec3 c = print.rgb + vec3(0.78) * (1.0 - print.a);
  float wa = wedge(a, 0.92, 11.0), wb = wedge(a, 2.72, 15.0) * 0.7;
  vec3 rainbow = 0.5 + 0.5 * cos(TAU * (r * 2.1 + abs(cos(a - 0.92)) * 1.4 + vec3(0.0, 0.33, 0.67)));
  vec3 shine = (rainbow * 0.75 + 0.18) * (wa + wb) * uShine;
  float printed = smoothstep(0.255, 0.262, r) * (1.0 - smoothstep(0.972, 0.979, r));
  vec3 silver = vec3(0.6) + 0.18 * sin(a * 2.0 + 0.6) + shine * 0.7;
  c = mix(silver, c * 0.96 + shine * 0.3, printed);
  // Clear plastic around the hole and at the rim.
  float clear = max(1.0 - smoothstep(0.205, 0.212, r), smoothstep(0.984, 0.99, r));
  c = mix(c, vec3(0.55) + 0.35 * (wa + wb), clear);
  float ring = exp(-pow((r - 0.165) / 0.006, 2.0));
  c += ring * 0.35;
  float alpha = mix(1.0, 0.34 + 0.4 * (wa + wb) + ring * 0.3, clear) * cover(0.115 - r);
  return vec4(c, alpha);
}
vec4 draw(vec2 uv) {
  float r = length(vAt), a = atan(vAt.y, vAt.x);
  float px = max(fwidth(r), 1e-5);
  vec2 q = turned(-uSpin) * vAt;
  vec4 c = uCompact > 0.5 ? cd(vAt, q, r, a, px) : vinyl(vAt, q, r, a, px);
  float seen = uAlpha * c.a * cover(r - 0.998);
  if (uFade > 0.0) seen *= uFade * pow(clamp(1.0 - (vAt.y + 1.0) / 1.3, 0.0, 1.0), 1.7);
  return premul(clamp(c.rgb, 0.0, 1.0), seen);
}`;

const EDGE_AT = `
/** From the middle of the lower side (0) over the right to the middle of the upper side (1): place and direction out. */
vec4 edgeAt(float t, float r) {
  float straight = 1.0 - r, bend = PI * 0.5 * r;
  float s = clamp(t, 0.0, 1.0) * (4.0 * straight + 2.0 * bend);
  if (s <= straight) return vec4(s, -1.0, 0.0, -1.0);
  s -= straight;
  if (s < bend) { float a = s / r; vec2 n = vec2(sin(a), -cos(a)); return vec4(vec2(straight, -straight) + n * r, n); }
  s -= bend;
  if (s <= straight * 2.0) return vec4(1.0, s - straight, 1.0, 0.0);
  s -= straight * 2.0;
  if (s < bend) { float a = s / r; vec2 n = vec2(cos(a), sin(a)); return vec4(vec2(straight) + n * r, n); }
  return vec4(straight - (s - bend), 1.0, 0.0, 1.0);
}
`;
const BARS_VERTEX = `
out vec2 vUv;
out vec3 vBar;
flat out vec2 vSize;
flat out vec2 vPlace;
uniform mat4 uView;
uniform float uSteps, uRound, uOut, uLong, uWide;
uniform vec4 uBars[16];
${EDGE_AT}
void main() {
  int i = gl_InstanceID % int(uSteps);
  float side = gl_InstanceID >= int(uSteps) ? -1.0 : 1.0;
  float t = (float(i) + 0.5) / uSteps;
  vec4 e = edgeAt(t, uRound);
  e.xz *= side;
  float level = uBars[i >> 2][i & 3];
  vec2 n = e.zw, across = vec2(-n.y, n.x);
  float len = level * uLong;
  vec2 c = vec2(float(gl_VertexID & 1), float(gl_VertexID >> 1));
  float w = uWide * 1.6;
  float along = mix(-w, len + w, c.y);
  float x = (c.x * 2.0 - 1.0) * w;
  vBar = vec3(x, along, 0.0);
  vSize = vec2(uWide, len);
  vPlace = vec2(t, level);
  vUv = vec2(0.0);
  gl_Position = uView * vec4(e.xy + n * (uOut + along) + across * x, 0.0, 1.0);
}`;
const BARS_HEAD = `
in vec3 vBar;
flat in vec2 vSize;
flat in vec2 vPlace;
uniform sampler2D uColors;
`;
const BARS = `
vec4 draw(vec2 uv) {
  float d = length(vec2(vBar.x, vBar.y - clamp(vBar.y, 0.0, vSize.y))) - vSize.x;
  vec4 c = pick(uColors, vPlace.x);
  return c * clamp(0.5 - d / max(fwidth(d), 1e-5), 0.0, 1.0) * (0.72 + 0.28 * vPlace.y);
}`;
const LINE_VERTEX = `
out vec2 vUv;
out vec3 vBar;
flat out vec2 vSize;
out vec2 vPlace;
uniform mat4 uView;
uniform float uSteps, uRound, uOut, uLong, uWide;
uniform vec4 uBars[16];
${EDGE_AT}
float levelAt(float t) {
  float x = clamp(t, 0.0, 1.0) * uSteps - 0.5;
  float i = floor(x), f = x - i;
  int last = int(uSteps) - 1;
  int b = clamp(int(i), 0, last), a = max(b - 1, 0), c = min(b + 1, last), d = min(b + 2, last);
  float p = uBars[a >> 2][a & 3], q = uBars[b >> 2][b & 3], r = uBars[c >> 2][c & 3], s = uBars[d >> 2][d & 3];
  f = clamp(f, 0.0, 1.0);
  return max(0.0, q + 0.5 * f * (r - p + f * (2.0 * p - 5.0 * q + 4.0 * r - s + f * (3.0 * (q - r) + s - p))));
}
void main() {
  float u = float(gl_VertexID >> 1) / 256.0 * 2.0;
  float side = u > 1.0 ? -1.0 : 1.0;
  float t = u > 1.0 ? 2.0 - u : u;
  vec4 e = edgeAt(t, uRound);
  e.xz *= side;
  float level = levelAt(t);
  float tall = level * uLong + uWide * 2.0;
  float along = mix(-uWide, tall + uWide, float(gl_VertexID & 1));
  vBar = vec3(0.0, along, tall);
  vSize = vec2(uWide, 0.0);
  vPlace = vec2(t, level);
  vUv = vec2(0.0);
  gl_Position = uView * vec4(e.xy + e.zw * (uOut + along), 0.0, 1.0);
}`;
const LINE_HEAD = `
in vec3 vBar;
flat in vec2 vSize;
in vec2 vPlace;
uniform sampler2D uColors;
`;
const LINE = `
vec4 draw(vec2 uv) {
  float px = max(fwidth(vBar.y), 1e-5);
  float line = clamp(0.5 - (abs(vBar.y - vBar.z + vSize.x) - vSize.x) / px, 0.0, 1.0);
  float below = clamp(vBar.y / max(vBar.z, 1e-4), 0.0, 1.0);
  float fill = below * below * 0.42 * clamp(0.5 - (vBar.y - vBar.z + vSize.x) / px, 0.0, 1.0) * step(0.0, vBar.y);
  vec4 c = pick(uColors, vPlace.x);
  return c * max(line, fill);
}`;

const ARM_HEAD = `
in vec2 vAt;
uniform float uArm, uShadow;
${SHAPES}
float rod(vec2 p, vec2 a, vec2 b, float r) { vec2 u = p - a, v = b - a; return length(u - v * clamp(dot(u, v) / dot(v, v), 0.0, 1.0)) - r; }
float brick(vec2 p, vec2 s, float r) { vec2 q = abs(p) - s + r; return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r; }
`;
const TONE_ARM = `
/** Along the arm: x from the pivot to the needle, y to its side. */
vec4 parts(vec2 p, float soft) {
  float bend = 0.055 * smoothstep(0.35, 1.25, p.x);
  float tube = rod(p, vec2(-0.2, 0.0), vec2(${(ARM - 0.12).toFixed(3)}, 0.055), 0.0165);
  vec2 h = turned(-0.36) * (p - vec2(${(ARM - 0.045).toFixed(3)}, 0.045));
  float head = brick(h, vec2(0.088, 0.034), 0.012);
  float weight = brick(p - vec2(-0.25, 0.0), vec2(0.075, 0.062), 0.016);
  float base = length(p) - 0.115;
  if (soft > 0.0) return vec4(1.0 - smoothstep(-soft, soft, min(min(tube, head), min(weight, base))));
  float side = p.y - bend;
  vec3 metal = vec3(0.46) + 0.5 * exp(-pow((side - 0.006) / 0.007, 2.0));
  vec4 c = vec4(0.0);
  // The base: a turned ring, lit from above.
  float r = length(p);
  vec2 v = turned(uArm) * p;
  vec3 plate = vec3(0.17 + 0.1 * v.y / 0.115) + 0.2 * exp(-pow((r - 0.105) / 0.006, 2.0)) * (0.6 + v.y / 0.13);
  c = over(premul(plate, cover(base)), c);
  c = over(premul(vec3(0.1) + 0.3 * exp(-pow((p.y - 0.022) / 0.018, 2.0)), cover(weight)), c);
  c = over(premul(metal, cover(tube)), c);
  c = over(premul(vec3(0.62 + 0.3 * v.y / 0.05), cover(r - 0.045)), c);
  c = over(premul(vec3(0.12) + 0.26 * exp(-pow((h.y - 0.018) / 0.011, 2.0)), cover(head)), c);
  return c;
}
vec4 draw(vec2 uv) {
  vec2 p = turned(-uArm) * (vAt - vec2(${PIVOT.x.toFixed(3)}, ${PIVOT.y.toFixed(3)}));
  vec2 s = turned(-uArm) * (vAt - vec2(${(PIVOT.x - 0.035).toFixed(3)}, ${(PIVOT.y - 0.05).toFixed(3)}));
  float shade = parts(s, 0.045).a * 0.5;
  return over(parts(p, 0.0), vec4(0.0, 0.0, 0.0, shade));
}`;

export class GlArtwork {
  private readonly view = new Float32Array(16);
  private readonly covers: Covers;
  private readonly levels = new Float32Array(RING);
  private readonly plane: PlaneAt = { x: 0, y: 0, z: 0, yaw: 0, pitch: 0, roll: 0, scale: 1 };
  private colors: GlTexture;
  private colorsVersion = -1;
  private readonly lamp = new Float32Array(4);

  private constructor(
    private readonly scope: GlScope,
    private readonly env: LayerEnv<typeof PARAMS>,
    private readonly halo: Program,
    private readonly card: Program,
    private readonly disc: Program,
    private readonly bars: Program,
    private readonly line: Program,
    private readonly arm: Program,
  ) {
    this.covers = new Covers(scope.context, env.quality.textureSize);
    this.colors = scope.texture({ width: 256, height: 1 }, new Uint8Array(1024));
  }

  static async create(scope: GlScope, env: LayerEnv<typeof PARAMS>): Promise<GlArtwork> {
    const quad = vertexSource(QUAD).source;
    const all = await Promise.all([
      scope.program(HALO, { vertex: quad, before: HALO_HEAD, label: "cover light" }),
      scope.program(CARD, { vertex: vertexSource(TILES).source, before: CARD_HEAD, label: "cover" }),
      scope.program(DISC, { vertex: quad, before: DISC_HEAD, label: "disc" }),
      scope.program(BARS, { vertex: vertexSource(BARS_VERTEX).source, before: BARS_HEAD, label: "ring" }),
      scope.program(LINE, { vertex: vertexSource(LINE_VERTEX).source, before: LINE_HEAD, label: "ring line" }),
      scope.program(TONE_ARM, { vertex: quad, before: ARM_HEAD, label: "tone arm" }),
    ]);
    return new GlArtwork(scope, env, ...all);
  }

  dispose(): void {
    this.covers.dispose();
  }

  draw(state: ArtworkState, target: RenderTarget): void {
    const { scope, covers } = this;
    const { gl } = scope;
    const { params } = this.env;
    const { now, before } = state.cover;
    if (!state.shown || !now) return;
    const soft = softCover(now, 0.55)?.canvas ?? null;
    const softBefore = before ? (softCover(before, 0.55)?.canvas ?? null) : null;
    covers.keep(now, before, soft, softBefore);
    const a = covers.texture(before ?? now);
    const b = covers.texture(now);
    const softB = soft && covers.texture(soft);
    const softA = (softBefore && covers.texture(softBefore)) ?? softB;
    if (!b) return;
    const from = a ?? b;
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);

    const { style } = state;
    const { way } = state.cover;
    const aspect = target.width / target.height;
    Object.assign(this.plane, state.at);
    const round = style === "square" || style === "record" ? (style === "record" ? 0.015 : params.num("rounding")) : 1;
    const wholeFlips = (style === "vinyl" || style === "cd") && state.change === "flip" && !state.cover.gentle && way < 1;
    if (wholeFlips) this.plane.yaw += way < 0.5 ? ease(way) * 180 : (ease(way) - 1) * 180;
    if (state.space) state.space.plane(this.view, this.plane);
    else planeMatrix(this.view, this.plane, aspect);

    const glow = params.num("glow") * (0.72 + 0.28 * state.pulse);
    if (softB) {
      const reach = 1.15;
      const wide = 1 + reach;
      const p = this.halo.use().t("uSoftA", softA).t("uSoftB", softB).f("uMix", before ? ease(way) : 1);
      p.f("uRound", round).f("uGlow", glow).f("uReach", reach).f("uShade", 0.42).f("uShadeAt", 0, -0.07);
      this.quad(p, 0, 0, wide, wide, 0, 0);
    }

    const ring = params.str("ring");
    if (ring !== "none") this.ring(state, ring, round);

    const mirror = params.num("reflection");
    for (let pass = mirror > 0 ? 0 : 1; pass < 2; pass += 1) {
      const fade = pass === 0 ? mirror * 0.55 : 0;
      if (style === "vinyl" || style === "cd") this.round(state, from, b, 0, fade, style === "cd", wholeFlips);
      else if (style === "record") {
        // While the sleeve turns over, it's empty as far as anyone can see.
        if (state.peek > 0.01) this.round(state, from, b, 0.03 + (PEEK - 0.03) * state.peek, fade, false, false);
        this.tiles(state, from, b, round, fade, target);
      } else this.tiles(state, from, b, round, fade, target);
    }
    if (style === "vinyl" && params.bool("arm")) this.quad(this.arm.use().f("uArm", state.arm), 0.55, 0.05, 1.05, 1.25, 0, 0.02);
    gl.disable(gl.BLEND);
  }

  private quad(p: Program, x: number, y: number, width: number, height: number, mirror: number, depth: number): void {
    const { gl } = this.scope;
    p.m("uView", this.view).f("uQuad", x, y, width, height).f("uMirror", mirror).f("uFloor", -1.03).f("uDepth", depth);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  private round(state: ArtworkState, from: GlTexture, to: GlTexture, x: number, fade: number, compact: boolean, flips: boolean): void {
    const { params, palette } = this.env;
    const { lamp } = this;
    const { way } = state.cover;
    const color = params.color("disc");
    const p = this.disc.use().t("uCoverA", from).t("uCoverB", to);
    // In a sleeve the label changes unseen.
    const mix = flips || state.style === "record" ? (way < 0.5 ? 0 : 1) : ease(way);
    p.f("uMix", state.cover.before ? mix : 1).f("uSpin", -state.angle).f("uLabel", params.num("label")).f("uFade", fade).f("uAlpha", 1).f("uCompact", compact ? 1 : 0);
    p.f("uDiscColor", color[0], color[1], color[2], color[3]);
    palette.ring(0, lamp);
    const shine = params.num("shine");
    p.f("uLampA", shine * (0.62 + 0.3 * lamp[0]), shine * (0.62 + 0.3 * lamp[1]), shine * (0.62 + 0.3 * lamp[2]));
    palette.ring(1 / palette.count, lamp);
    p.f("uLampB", shine * (0.48 + 0.26 * lamp[0]), shine * (0.48 + 0.26 * lamp[1]), shine * (0.48 + 0.26 * lamp[2])).f("uShine", shine);
    const radius = state.style === "record" ? 0.965 : 1;
    if (radius === 1) return this.quad(p, 0, 0, 1.01, 1.01, fade > 0 ? 1 : 0, 0);
    // The disc's own middle: the plane, moved.
    const { view } = this;
    const x0 = view[12];
    const y0 = view[13];
    const z0 = view[14];
    const w0 = view[15];
    for (let i = 0; i < 4; i += 1) view[12 + i] += view[i] * x;
    for (let i = 0; i < 12; i += 1) view[i] *= radius;
    this.quad(p, 0, 0, 1.01, 1.01, fade > 0 ? 1 : 0, 0);
    for (let i = 0; i < 12; i += 1) view[i] /= radius;
    view[12] = x0;
    view[13] = y0;
    view[14] = z0;
    view[15] = w0;
  }

  private tiles(state: ArtworkState, from: GlTexture, to: GlTexture, round: number, fade: number, target: RenderTarget): void {
    const { gl } = this.scope;
    const { params } = this.env;
    const { cover } = state;
    const changing = cover.before !== null;
    const way = state.style === "record" ? state.sleeve : cover.way;
    const change = cover.gentle || !changing ? "fade" : state.change;
    const own = state.style === "square" ? params.num("pieces") : 1;
    const side = own > 1 ? own : change === "pieces" ? 6 : 1;
    const p = this.card.use().t("uCoverA", from).t("uCoverB", to).m("uView", this.view);
    p.f("uSide", side)
      .f("uGap", own > 1 ? 0.035 : 0)
      .f("uTileRound", own > 1 ? 0.1 : side > 1 ? 0.01 : 0)
      .f("uGrow", 1.5 / Math.max(8, state.layout.half))
      .f("uDim", own > 1 ? 1 : 0)
      .f("uLift", own > 1 ? params.num("lift") : 0)
      .f("uRound", round)
      .f("uSpin", state.style === "circle" ? -state.angle : 0)
      .f("uSheen", state.at.yaw * 0.09 - state.at.pitch * 0.05 - 0.55)
      .f("uFade", fade)
      .f("uMirror", fade > 0 ? 1 : 0)
      .f("uFloor", -1.03)
      .v("uBands", state.bands.levels, 4);
    const count = side * side;
    // Pieces that rise cover their neighbors.
    if (target.depth) gl.enable(gl.DEPTH_TEST);
    if (change === "slide") {
      if (target.depth) gl.disable(gl.DEPTH_TEST);
      const t = ease(way);
      p.f("uTurnOver", 0).f("uMix", 0).f("uShift", -2.3 * t).f("uAlpha", 1 - t);
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, count);
      p.f("uMix", 1).f("uShift", 2.3 * (1 - t)).f("uAlpha", t);
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, count);
      return;
    }
    const over = change === "flip" || change === "pieces";
    p.f("uTurnOver", over ? way : 0).f("uMix", !changing ? 1 : over ? 0 : ease(way)).f("uShift", 0).f("uAlpha", 1);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, count);
    if (target.depth) gl.disable(gl.DEPTH_TEST);
  }

  private ring(state: ArtworkState, kind: string, round: number): void {
    const { gl } = this.scope;
    const { params } = this.env;
    const table = params.gradient("ring_colors");
    if (table.version !== this.colorsVersion) {
      this.colorsVersion = table.version;
      this.scope.upload(this.colors, table.data);
    }
    this.levels.set(state.ring.levels);
    const p = (kind === "bars" ? this.bars : this.line).use().t("uColors", this.colors).m("uView", this.view).v("uBars", this.levels, 4);
    // A bar is half as wide as its share of the edge, and never thinner than a pixel.
    const pixel = 1 / Math.max(1, state.layout.half);
    // Around sharp corners there would be hardly any bars.
    const bend = Math.max(round, 0.24);
    const share = (4 * (1 - bend) + Math.PI * bend) / RING;
    p.f("uSteps", RING).f("uRound", bend).f("uOut", 0.09).f("uLong", params.num("ring_length"));
    if (kind === "bars") {
      p.f("uWide", Math.max(pixel * 0.75, share * 0.26));
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, RING * 2);
    } else {
      p.f("uWide", Math.max(pixel, 0.0075));
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 514);
    }
  }
}
