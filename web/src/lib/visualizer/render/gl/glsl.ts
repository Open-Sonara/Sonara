/**
 * The GLSL every picture shares: standard uniforms (one block, filled once per frame) and helper functions. A fragment
 * shader of ours only writes `vec4 draw(vec2 uv)`: uv is 0–1 from the bottom left, the result premultiplied sRGB.
 * Names and meanings are a contract (web/docs/VISUALIZER.md); presets with code of their own rely on them.
 */

/** Samplers with a fixed unit; a program's own samplers start after them. */
export const SHARED_SAMPLERS = { uAudio: 0, uPaletteMap: 1, uArtwork: 2, uNoise: 3 } as const;
export const FIRST_FREE_UNIT = 4;

/** Order of the vec4s in the block; uniforms.ts writes them in the same order. */
export const FRAME_BLOCK = `layout(std140) uniform SonaraFrame {
  vec4 uClock;
  vec4 uLevels;
  vec4 uPulse;
  vec4 uTone;
  vec4 uState;
  vec4 uPointer;
  vec4 uLook;
  vec4 uInfo;
  vec4 uCount;
  vec4 uPalette[6];
  vec4 uBackground;
  vec4 uInk;
};
#define uTime uClock.x
#define uDelta uClock.y
#define uPosition uClock.z
#define uDuration uClock.w
#define uBass uLevels.x
#define uMid uLevels.y
#define uTreble uLevels.z
#define uEnergy uLevels.w
#define uBeat uPulse.x
#define uBeatPhase uPulse.y
#define uOnset uPulse.z
#define uFlux uPulse.w
#define uCentroid uTone.x
#define uBalance uTone.y
#define uWidth uTone.z
#define uLoudness uTone.w
#define uPlaying uState.x
#define uBpm uState.y
#define uPeak uState.z
#define uSeed uState.w
#define uMotion uLook.x
#define uDetail uLook.y
#define uIntensity uLook.z
#define uPixelRatio uLook.w
#define uPaletteCount uInfo.x
#define uPaletteTurn uInfo.y
#define uArtworkAspect uInfo.z
#define uHasArtwork uInfo.w
#define uFrame uCount.x
`;

const HELPERS = `
const float PI = 3.14159265359;
const float TAU = 6.28318530718;

/** Centered coordinates: y −1…1 (up), x by the picture's shape, so circles are round. */
vec2 centered(vec2 uv) { return (uv * 2.0 - 1.0) * vec2(uResolution.x / uResolution.y, 1.0); }
mat2 turned(float a) { float c = cos(a), s = sin(a); return mat2(c, s, -s, c); }

float hash1(float n) { return fract(sin(n * 127.1) * 43758.5453); }
float hash(vec2 p) { vec3 q = fract(vec3(p.xyx) * 0.1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
vec2 hash2(vec2 p) { vec3 q = fract(vec3(p.xyx) * vec3(0.1031, 0.1030, 0.0973)); q += dot(q, q.yzx + 33.33); return fract((q.xx + q.yz) * q.zy); }
/** Smooth noise, 0–1. */
float noise(vec2 p) {
  vec2 i = floor(p), f = fract(p);
  vec2 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
  return mix(mix(hash(i), hash(i + vec2(1, 0)), u.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), u.x), u.y);
}
/** Four octaves of noise, 0–1. */
float fbm(vec2 p) {
  float sum = 0.0, amp = 0.5;
  for (int i = 0; i < 4; i++) { sum += amp * noise(p); p = mat2(1.6, 1.2, -1.2, 1.6) * p + 17.3; amp *= 0.5; }
  return sum / 0.9375;
}

/** How loud a frequency is, 0–1: x from 0 (30 Hz) to 1 (16 kHz), evenly by octave. */
float spectrum(float x) { return texture(uAudio, vec2(clamp(x, 0.0, 1.0) * 0.998 + 0.001, 0.25)).r; }
vec2 spectrumLR(float x) { return texture(uAudio, vec2(clamp(x, 0.0, 1.0) * 0.998 + 0.001, 0.25)).gb; }
/** The same, falling slowly: for peaks. */
float spectrumPeak(float x) { return texture(uAudio, vec2(clamp(x, 0.0, 1.0) * 0.998 + 0.001, 0.25)).a; }
/** The sound's shape, −1…1, x from 0 (older) to 1 (now). */
float wave(float x) { return texture(uAudio, vec2(clamp(x, 0.0, 1.0) * 0.998 + 0.001, 0.75)).r; }
vec2 waveLR(float x) { return texture(uAudio, vec2(clamp(x, 0.0, 1.0) * 0.998 + 0.001, 0.75)).gb; }

/** The palette as a ring: 0 is the first color, 1 the first again. */
vec3 palette(float t) { return texture(uPaletteMap, vec2(t + uPaletteTurn + 0.5 / 256.0, 0.5)).rgb; }
/** From the first color (0) to the last (1). */
vec3 ramp(float t) { return palette(clamp(t, 0.0, 1.0) * (uPaletteCount - 1.0) / uPaletteCount); }

/** The cover, premultiplied; uv 0–1 from the bottom left of the cover. Transparent outside and without a cover. */
vec4 artwork(vec2 uv) {
  vec2 inside = step(vec2(0.0), uv) * step(uv, vec2(1.0));
  return texture(uArtwork, vec2(uv.x, 1.0 - uv.y)) * inside.x * inside.y * uHasArtwork;
}

/** Color and opacity → what draw() returns. */
vec4 premul(vec3 color, float alpha) { return vec4(color * alpha, alpha); }
/** a over b, both premultiplied. */
vec4 over(vec4 a, vec4 b) { return a + b * (1.0 - a.a); }
float luma(vec3 c) { return dot(c, vec3(0.2126, 0.7152, 0.0722)); }
/** 1 inside, 0 outside, one pixel soft. d: a distance in centered() units. */
float edge(float d) { return clamp(0.5 - d * uResolution.y * 0.5, 0.0, 1.0); }
/** A gradient parameter at 0–1, premultiplied. */
vec4 pick(sampler2D gradient, float t) { vec4 c = texture(gradient, vec2(clamp(t, 0.0, 1.0) * 0.996 + 0.002, 0.5)); return vec4(c.rgb * c.a, c.a); }
/** An image parameter; uv from the bottom left. */
vec4 picture(sampler2D image, vec2 uv) { return texture(image, vec2(uv.x, 1.0 - uv.y)); }
`;

const FRAGMENT_HELPERS = `/** Even grain, −0.5…0.5, another for each pixel: against bands in soft gradients (add grain() / 255). */
float grain() { return texelFetch(uNoise, ivec2(gl_FragCoord.xy) & 63, 0).r - 0.5; }
/** 0–1, another for each pixel and frame: where a ray starts, when a pass averages over time. */
float jitter() { return fract(grain() + uFrame * 0.6180339887); }
`;

const PRECISION = `#version 300 es
precision highp float;
precision highp int;
precision highp sampler2D;
`;

export const VERTEX = `#version 300 es
precision highp float;
out vec2 vUv;
void main() {
  vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0);
  vUv = p * 0.5 + 0.5;
  gl_Position = vec4(p, 0.0, 1.0);
}
`;

export interface FragmentOptions {
  /** `uniform` lines and helper functions of this kind of layer, before the body. */
  before?: string;
  defines?: Record<string, string | number>;
  /** Raw: the body has its own `main`, outputs and only gets the header it asks for. */
  raw?: boolean;
  /** What stands after the body instead of the usual `main` (a raw body has none by itself). */
  main?: string;
}

export interface BuiltSource {
  source: string;
  /** Lines before the body: compiler messages are counted from there. */
  headerLines: number;
}

const countLines = (text: string) => text.split("\n").length - 1;

/** Puts the header before a body that defines `vec4 draw(vec2 uv)`. */
export function fragmentSource(body: string, options: FragmentOptions = {}): BuiltSource {
  const defines = Object.entries(options.defines ?? {})
    .map(([name, value]) => `#define ${name} ${value}\n`)
    .join("");
  const uniforms = "uniform vec2 uResolution;\nuniform sampler2D uAudio, uPaletteMap, uArtwork, uNoise;\n";
  const head = `${PRECISION}${defines}${options.raw ? "" : `${FRAME_BLOCK}${uniforms}in vec2 vUv;\nout vec4 fragColor;\n${HELPERS}${FRAGMENT_HELPERS}`}${options.before ?? ""}\n`;
  const main = options.main ?? (options.raw ? "" : "\nvoid main() { fragColor = draw(vUv); }\n");
  return { source: `${head}${body}${main}`, headerLines: countLines(head) };
}

/** The header for vertex shaders that want the standard uniforms (instanced particles, meshes). */
export function vertexSource(body: string, before = ""): BuiltSource {
  const head = `${PRECISION}${FRAME_BLOCK}uniform vec2 uResolution;\nuniform sampler2D uAudio, uPaletteMap, uArtwork, uNoise;\n${HELPERS}${before}\n`;
  return { source: `${head}${body}`, headerLines: countLines(head) };
}

/** "ERROR: 0:123: 'x' : undeclared identifier" → the line in the body and the message. */
export function parseErrors(log: string, headerLines: number, bodyLines: number): { line: number; message: string }[] {
  const out: { line: number; message: string }[] = [];
  for (const raw of log.split("\n")) {
    const match = /^\s*(?:ERROR|WARNING)?:?\s*\d+[:(](\d+)\)?\s*:?\s*(.+?)\s*\0?$/i.exec(raw);
    if (!match || /^WARNING/i.test(raw.trim())) continue;
    const line = Number(match[1]) - headerLines;
    out.push({ line: Math.max(1, Math.min(bodyLines, line)), message: match[2] });
    if (out.length >= 20) break;
  }
  if (!out.length && log.trim()) out.push({ line: 1, message: log.trim().slice(0, 300) });
  return out;
}
