/**
 * Light for 3D layers: one sun, a sky and a ground light (hemisphere), up to four point lights, emissive surfaces, fog
 * that fades into the environment's gradient, and plausible shading (diffuse and a GGX highlight with Fresnel). Light is
 * worked out in linear values and given back as sRGB, so it mixes like the rest of the engine. Colors come in as sRGB.
 */
import type { Program } from "../gl/program";
import type { Space } from "../types";
import { set3, vec3 } from "./math";

export const MAX_POINT_LIGHTS = 4;

/** Uniforms and functions; put it in `before` of a fragment (or vertex) shader. */
export const LIGHT_GLSL = `
uniform vec3 uEye, uCamRight, uCamUp, uCamForward;
uniform vec2 uLens;
uniform vec4 uSun;
uniform vec3 uSunColor, uSkyLight, uGroundLight;
uniform vec4 uLightPos[${MAX_POINT_LIGHTS}];
uniform vec4 uLightColor[${MAX_POINT_LIGHTS}];
uniform float uLightCount;
uniform vec4 uFog;
uniform vec3 uZenith, uHorizon, uNadir;
uniform vec4 uGlow;

vec3 linear(vec3 c) { return pow(max(c, 0.0), vec3(2.2)); }
vec3 display(vec3 c) { return pow(max(c, 0.0), vec3(1.0 / 2.2)); }

/** The view ray through a point of the picture, uv 0–1. */
vec3 rayAt(vec2 uv) {
  vec2 p = (uv * 2.0 - 1.0) * uLens;
  return normalize(uCamForward + uCamRight * p.x + uCamUp * p.y);
}

/** The environment in a direction: zenith, horizon, ground, and the glow around the sun. Linear. */
vec3 environment(vec3 dir) {
  float y = dir.y;
  vec3 sky = mix(uHorizon, uZenith, smoothstep(-0.02, 0.36, y));
  vec3 below = mix(uHorizon, uNadir, smoothstep(0.0, 0.25, -y));
  vec3 c = y >= 0.0 ? sky : below;
  float toward = max(dot(dir, uSun.xyz), 0.0);
  return c + uSunColor * (pow(toward, 90.0) * uGlow.x + pow(toward, 600.0) * uGlow.y) + uHorizon * pow(toward, 30.0) * uGlow.x * 0.6;
}

/** Fog toward the environment behind the point; uFog: density, falling with height, start, most. */
vec3 fogged(vec3 color, vec3 p) {
  vec3 d = p - uEye;
  float dist = length(d);
  float along = max(0.0, dist - uFog.z);
  float thick = uFog.x * exp(-max(0.0, p.y) * uFog.y);
  float f = min(uFog.w, 1.0 - exp(-along * thick));
  return mix(color, environment(d / max(dist, 1e-4)), f);
}

float ggx(float nh, float a) {
  float a2 = a * a;
  float d = nh * nh * (a2 - 1.0) + 1.0;
  return a2 / (PI * d * d);
}

/** One light from direction l with color c (linear, intensity in it). */
vec3 lightFrom(vec3 l, vec3 c, vec3 n, vec3 v, vec3 albedo, float rough, float metal) {
  float nl = max(dot(n, l), 0.0);
  if (nl <= 0.0) return vec3(0.0);
  vec3 h = normalize(l + v);
  float nv = max(dot(n, v), 1e-3);
  float a = max(rough * rough, 0.02);
  float k = a * 0.5;
  float g = nl * nv / ((nl * (1.0 - k) + k) * (nv * (1.0 - k) + k));
  vec3 f0 = mix(vec3(0.04), albedo, metal);
  vec3 fresnel = f0 + (1.0 - f0) * pow(1.0 - max(dot(h, v), 0.0), 5.0);
  // Kept below a ceiling: tiny highlights on moving things would sparkle.
  vec3 spec = min(fresnel * ggx(max(dot(n, h), 0.0), a) * g / (4.0 * nv), vec3(12.0));
  vec3 diffuse = (1.0 - fresnel) * (1.0 - metal) * albedo;
  return (diffuse + spec) * c * nl;
}

/**
 * A surface at p with normal n: albedo in sRGB, roughness and metalness 0–1, emissive linear (above 1 is fine).
 * Returns linear light, without fog.
 */
vec3 shade(vec3 p, vec3 n, vec3 albedo, float rough, float metal, vec3 emissive) {
  vec3 v = normalize(uEye - p);
  if (dot(n, v) < 0.0) n = -n;
  vec3 base = linear(albedo);
  vec3 c = lightFrom(uSun.xyz, uSunColor * uSun.w, n, v, base, rough, metal);
  for (int i = 0; i < ${MAX_POINT_LIGHTS}; i++) {
    if (float(i) >= uLightCount) break;
    vec3 d = uLightPos[i].xyz - p;
    float dist = length(d);
    float range = uLightPos[i].w;
    float fall = pow(clamp(1.0 - pow(dist / range, 4.0), 0.0, 1.0), 2.0) / (1.0 + dist * dist);
    c += lightFrom(d / max(dist, 1e-4), uLightColor[i].rgb * fall, n, v, base, rough, metal);
  }
  vec3 hemi = mix(uGroundLight, uSkyLight, n.y * 0.5 + 0.5);
  vec3 f0 = mix(vec3(0.04), base, metal);
  vec3 reflected = environment(reflect(-v, n)) * (f0 + (1.0 - f0) * pow(1.0 - max(dot(n, v), 0.0), 5.0)) * (1.0 - rough * 0.7);
  c += hemi * base * (1.0 - metal) + reflected;
  return c + emissive;
}
`;

/** What a layer sets once per frame; `apply` gives it to a program. Colors sRGB 0–1 (as the palette gives them). */
export class Lights {
  /** Toward the sun. */
  readonly sun = vec3(0.3, 0.5, -0.8);
  readonly sunColor = vec3(1, 0.95, 0.85);
  sunStrength = 2.2;
  readonly sky = vec3(0.35, 0.4, 0.55);
  readonly ground = vec3(0.12, 0.1, 0.1);
  readonly zenith = vec3(0.05, 0.08, 0.2);
  readonly horizon = vec3(0.4, 0.3, 0.4);
  readonly nadir = vec3(0.05, 0.05, 0.06);
  /** Halo and disc around the sun in the environment. */
  glow = 0.6;
  disc = 0;
  fogDensity = 0.02;
  fogHeight = 0;
  fogStart = 0;
  fogMost = 1;
  /** x, y, z, range per light. */
  readonly points = new Float32Array(MAX_POINT_LIGHTS * 4);
  /** Linear color × intensity per light. */
  readonly pointColors = new Float32Array(MAX_POINT_LIGHTS * 4);
  pointCount = 0;
  private readonly linear = new Float32Array(3 * 7);

  /** The sun from the camera's side: `heading` 0 = straight ahead, degrees; `elevation` above the horizon. */
  aim(heading: number, elevation: number): this {
    const h = (heading * Math.PI) / 180;
    const e = (elevation * Math.PI) / 180;
    set3(this.sun, Math.sin(h) * Math.cos(e), Math.sin(e), -Math.cos(h) * Math.cos(e));
    return this;
  }

  /** A point light at x, y, z with an sRGB color and strength; beyond `range` it gives nothing. */
  point(index: number, x: number, y: number, z: number, range: number, color: ArrayLike<number>, strength: number): void {
    if (index < 0 || index >= MAX_POINT_LIGHTS) return;
    const p = this.points;
    p[index * 4] = x;
    p[index * 4 + 1] = y;
    p[index * 4 + 2] = z;
    p[index * 4 + 3] = Math.max(0.01, range);
    const c = this.pointColors;
    for (let k = 0; k < 3; k += 1) c[index * 4 + k] = Math.pow(Math.max(0, color[k]), 2.2) * strength;
    this.pointCount = Math.max(this.pointCount, index + 1);
  }

  apply(program: Program, space: Space, aspect: number): void {
    const v = space.view;
    const lens = Math.tan((space.fov * Math.PI) / 360);
    program.f("uEye", space.eye[0], space.eye[1], space.eye[2]);
    program.f("uCamRight", v[0], v[4], v[8]).f("uCamUp", v[1], v[5], v[9]).f("uCamForward", -v[2], -v[6], -v[10]);
    program.f("uLens", lens * aspect, lens);
    const s = this.sun;
    const len = Math.hypot(s[0], s[1], s[2]) || 1;
    program.f("uSun", s[0] / len, s[1] / len, s[2] / len, this.sunStrength);
    this.put(program, "uSunColor", 0, this.sunColor);
    this.put(program, "uSkyLight", 3, this.sky);
    this.put(program, "uGroundLight", 6, this.ground);
    this.put(program, "uZenith", 9, this.zenith);
    this.put(program, "uHorizon", 12, this.horizon);
    this.put(program, "uNadir", 15, this.nadir);
    program.f("uGlow", this.glow, this.disc, 0, 0);
    program.f("uFog", this.fogDensity, this.fogHeight, this.fogStart, this.fogMost);
    program.v("uLightPos", this.points, 4).v("uLightColor", this.pointColors, 4).f("uLightCount", this.pointCount);
  }

  private put(program: Program, name: string, at: number, c: Float32Array): void {
    const lin = this.linear;
    for (let i = 0; i < 3; i += 1) lin[at + i] = Math.pow(Math.max(0, c[i]), 2.2);
    program.f(name, lin[at], lin[at + 1], lin[at + 2]);
  }
}
