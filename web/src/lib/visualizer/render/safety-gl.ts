/** The last pass in WebGL: brightness, contrast, clipping without hue shifts, the flash limiter (safety.ts), grain. */
import type { GlContext } from "./gl/context";
import type { Program } from "./gl/program";
import type { GlScope } from "./gl/scope";
import type { GlTexture, PingPong, RenderTarget } from "./gl/targets";
import { FLASH, GRID_H, GRID_W, type SafetySettings } from "./safety";

const COMMON = `
uniform sampler2D uPicture;
uniform float uBrightness, uContrast;
vec3 toLinear(vec3 c) { return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c)); }
vec3 toSrgb(vec3 c) { return mix(c * 12.92, 1.055 * pow(max(c, 0.0), vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c)); }
/** What the person set. What a channel has above 1 goes to the others too: strong light turns white, not yellow or cyan. */
vec4 adjusted(vec2 uv) {
  vec4 c = max(texture(uPicture, uv), 0.0);
  float a = min(1.0, c.a);
  vec3 rgb = max((c.rgb - 0.5 * a) * uContrast + 0.5 * a, 0.0) * uBrightness;
  rgb = min(min(rgb, 1.0) + dot(max(rgb - 1.0, 0.0), vec3(0.22)), 1.0);
  return vec4(rgb, max(a, max(rgb.r, max(rgb.g, rgb.b))));
}
`;

const define = (name: string, value: number) => `const float ${name} = ${value.toFixed(5)};\n`;
const NUMBERS = `
const ivec2 GRID = ivec2(${GRID_W}, ${GRID_H});
const ivec2 REACH = ivec2(${FLASH.reachX}, ${FLASH.reachY});
${define("CHANGE", FLASH.change)}${define("DARKER", FLASH.darker)}${define("COOLING", FLASH.cooling)}${define("HOT", FLASH.hot)}${define("AREA", FLASH.area)}${define("RATE", FLASH.rate)}${define("HOLD", FLASH.hold)}${define("RELEASE", FLASH.release)}
uniform float uStep;
`;

/** 64 × 18: the left half holds each cell's luminance, the right half its red signal. 8 × 8 looks per cell. */
const MEASURE = `
vec4 draw(vec2 uv) {
  ivec2 at = ivec2(gl_FragCoord.xy);
  bool red = at.x >= GRID.x;
  vec2 cell = vec2(at.x % GRID.x, at.y);
  vec3 sum = vec3(0.0);
  for (int y = 0; y < 8; y++) for (int x = 0; x < 8; x++) sum += toLinear(adjusted((cell + (vec2(x, y) + 0.5) / 8.0) / vec2(GRID)).rgb);
  sum /= 64.0;
  float signal = red ? (sum.r > 0.0 && sum.r >= 0.8 * (sum.r + sum.g + sum.b) ? max(0.0, sum.r - sum.g - sum.b) * 1.6 : 0.0) : dot(sum, vec3(0.2126, 0.7152, 0.0722));
  return vec4(signal, 0.0, 0.0, 1.0);
}
`;

/** Per signal: turning point, direction, heat. */
const DETECT = `
uniform sampler2D uCells, uBefore;
uniform float uFresh;
vec4 draw(vec2 uv) {
  ivec2 at = ivec2(gl_FragCoord.xy);
  float now = texelFetch(uCells, at, 0).r;
  if (uFresh > 0.5) return vec4(now, 0.0, 0.0, 1.0);
  vec4 s = texelFetch(uBefore, at, 0);
  float ref = s.x, direction = s.y, heat = s.z * exp(-uStep / COOLING);
  if (direction > 0.0 && now > ref) ref = now;
  else if (direction < 0.0 && now < ref) ref = now;
  else if (abs(now - ref) >= CHANGE && min(now, ref) < DARKER) {
    direction = now > ref ? 1.0 : -1.0;
    ref = now;
    heat += 1.0;
  }
  return vec4(ref, direction, heat, 1.0);
}
`;

/** Per cell: how much of the last output stays, that output's luminance and red signal, seconds left to hold. */
const DECIDE = `
uniform sampler2D uCells, uHeat, uBefore;
uniform float uFresh, uReduced;
float excess(float from, float to) { float d = abs(to - from), most = RATE * uStep; return d > most ? (d - most) / d : 0.0; }
vec4 draw(vec2 uv) {
  ivec2 at = ivec2(gl_FragCoord.xy);
  vec2 now = vec2(texelFetch(uCells, at, 0).r, texelFetch(uCells, at + ivec2(GRID.x, 0), 0).r);
  if (uFresh > 0.5) return vec4(0.0, now, 0.0);
  vec4 before = texelFetch(uBefore, at, 0);
  float hot = 0.0, areaNow = 0.0, areaBefore = 0.0;
  // At the edge the neighborhood moves inside instead of getting smaller.
  ivec2 size = 2 * REACH + 1;
  ivec2 first = clamp(at - REACH, ivec2(0), GRID - size);
  for (int y = first.y; y < first.y + size.y; y++) for (int x = first.x; x < first.x + size.x; x++) {
    float heat = max(texelFetch(uHeat, ivec2(x, y), 0).z, texelFetch(uHeat, ivec2(x + GRID.x, y), 0).z);
    hot += heat > HOT ? 1.0 : 0.0;
    if (uReduced > 0.5) {
      areaNow += texelFetch(uCells, ivec2(x, y), 0).r;
      areaBefore += texelFetch(uBefore, ivec2(x, y), 0).y;
    }
  }
  float count = float(size.x * size.y);
  float held = hot / count >= AREA ? HOLD : max(0.0, before.w - uStep);
  float keep = min(1.0, held / RELEASE) * max(excess(before.y, now.x), excess(before.z, now.y));
  if (uReduced > 0.5) keep = max(keep, excess(areaBefore / count, areaNow / count));
  return vec4(keep, mix(now, before.yz, keep), held);
}
`;

const FINAL = `
uniform sampler2D uKeep, uLast;
uniform float uLimited, uGrain;
vec4 draw(vec2 uv) {
  vec4 c = adjusted(uv);
  if (uLimited > 0.5) {
    float keep = texture(uKeep, uv).r;
    if (keep > 0.002) {
      // In linear light, where luminance is a plain sum: then the mix changes it by exactly as much as was worked out.
      vec4 last = texture(uLast, uv);
      c = vec4(toSrgb(mix(toLinear(c.rgb), toLinear(clamp(last.rgb, 0.0, 1.0)), keep)), mix(c.a, last.a, keep));
    }
  }
  c.rgb += grain() * uGrain * step(0.002, c.a);
  return clamp(c, 0.0, 1.0);
}
`;

const CELLS_W = GRID_W * 2;

export class FinalPass {
  private readonly scope: GlScope;
  private measure!: Program;
  private detect!: Program;
  private decide!: Program;
  private final!: Program;
  private readonly cells: RenderTarget;
  private readonly heat: PingPong;
  private readonly keep: PingPong;
  private last: PingPong | null = null;
  private fresh = true;

  private constructor(private readonly context: GlContext) {
    this.scope = context.scope("safety");
    const grid = { height: GRID_H, format: "rgba16f", filter: "nearest" } as const;
    this.cells = this.scope.target({ ...grid, width: CELLS_W });
    this.heat = this.scope.pingPong({ ...grid, width: CELLS_W });
    // Linear: the picture reads it between the cells, so held areas have soft borders.
    this.keep = this.scope.pingPong({ ...grid, width: GRID_W, filter: "linear" });
  }

  static async create(context: GlContext): Promise<FinalPass> {
    const pass = new FinalPass(context);
    const before = `${COMMON}${NUMBERS}`;
    [pass.measure, pass.detect, pass.decide, pass.final] = await Promise.all([MEASURE, DETECT, DECIDE, FINAL].map((body) => pass.scope.program(body, { before, label: "safety" })));
    return pass;
  }

  /** Nothing before the next frame counts (another picture on purpose, a jump in time). */
  reset(): void {
    this.fresh = true;
  }

  private set(program: Program, picture: GlTexture, safety: SafetySettings, dt: number): Program {
    return program.use().t("uPicture", picture).f("uBrightness", safety.brightness).f("uContrast", safety.contrast).f("uStep", dt);
  }

  /** From the finished scene to the canvas (`output` null) or into a target. */
  run(picture: GlTexture, width: number, height: number, safety: SafetySettings, dt: number, output: RenderTarget | null = null): void {
    const { scope, cells, heat, keep } = this;
    const limited = safety.flashing !== "full" && !output;
    if (limited) {
      const w = Math.max(1, width >> 1);
      const h = Math.max(1, height >> 1);
      if (!this.last) this.last = scope.pingPong({ width: w, height: h, format: "rgba16f" });
      else if (this.last.read.width !== w || this.last.read.height !== h) {
        scope.resize(this.last.read, w, h);
        scope.resize(this.last.write, w, h);
        this.fresh = true;
      }
      this.set(this.measure, picture, safety, dt);
      scope.draw(this.measure, cells);
      const fresh = this.fresh ? 1 : 0;
      this.detect.use().t("uCells", cells.texture).t("uBefore", heat.read.texture).f("uFresh", fresh).f("uStep", dt);
      scope.draw(this.detect, heat.write);
      heat.swap();
      this.decide.use().t("uCells", cells.texture).t("uHeat", heat.read.texture).t("uBefore", keep.read.texture);
      this.decide.f("uFresh", fresh).f("uStep", dt).f("uReduced", safety.flashing === "reduced" ? 1 : 0);
      scope.draw(this.decide, keep.write);
      keep.swap();
      this.fresh = false;
    }
    const { gl } = this.context;
    this.set(this.final, picture, safety, dt).f("uLimited", limited ? 1 : 0);
    if (limited) this.final.t("uKeep", keep.read.texture).t("uLast", this.last!.read.texture);
    this.final.f("uGrain", 1 / 255);
    if (output) return scope.draw(this.final, output);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, width, height);
    this.context.fill(this.final, width, height);
    if (!limited) return;
    // The same once more, small: what the next frame is mixed with.
    this.final.f("uGrain", 0);
    scope.draw(this.final, this.last!.write);
    this.last!.swap();
  }

  /** How much is held back right now, 0–1 (for tests and the lab; waits for the graphics card). */
  measureKeep(): number {
    const { gl } = this.context;
    const pixels = new Float32Array(GRID_W * GRID_H * 4);
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.keep.read.framebuffer);
    gl.readPixels(0, 0, GRID_W, GRID_H, gl.RGBA, gl.FLOAT, pixels);
    let most = 0;
    for (let i = 0; i < pixels.length; i += 4) most = Math.max(most, pixels[i]);
    return most;
  }

  dispose(): void {
    this.scope.dispose();
  }
}
