/** The last pass in WebGL: brightness, contrast, clipping without hue shifts, the flash limiter (safety.ts), grain. */
import type { GlContext } from "./gl/context";
import type { Program } from "./gl/program";
import type { GlScope } from "./gl/scope";
import type { GlTexture, PingPong, RenderTarget } from "./gl/targets";
import { FLASH, GRID_H, GRID_W, PARTS, SUB_H, SUB_W, type SafetySettings } from "./safety";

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
const ivec2 SUBS = ivec2(${SUB_W}, ${SUB_H});
const int PARTS = ${PARTS};
const int TOGETHER = ${FLASH.together};
const ivec2 REACH = ivec2(${FLASH.reachX}, ${FLASH.reachY});
${define("CHANGE", FLASH.change)}${define("DARKER", FLASH.darker)}${define("SLOPE", FLASH.slope)}${define("MOMENT", FLASH.moment)}${define("RECENT", FLASH.recent)}
${define("COOLING", FLASH.cooling)}${define("HOT", FLASH.hot)}${define("AREA", FLASH.area)}${define("AGAINST", FLASH.against)}${define("RATE", FLASH.rate)}${define("CALM", FLASH.calm)}${define("HOLD", FLASH.hold)}${define("RELEASE", FLASH.release)}
uniform float uStep;
/** How much of "from" has to stay so that the mix is no further than "most" from it (linear light: exact). */
float excess(float from, float to, float most) { float d = abs(to - from); return d > most ? (d - most) / d : 0.0; }
/** The same for red, which is cut off at 0 only now: a mix that stays below 0 isn't red at all. */
float redExcess(float from, float to, float most) {
  float goal = max(from, 0.0) + (to > from ? most : -most);
  if (to > from) return to > goal ? (to - goal) / (to - from) : 0.0;
  return goal > 0.0 && to < goal ? (goal - to) / (from - to) : 0.0;
}
`;

/**
 * 128 × 72 parts (4 × 4 per cell): luminance, and red signal (as redSignal in safety.ts) before it is cut off at 0, so
 * that the red of a mix is the mix of the two. Enough looks per part that thin lines can't slip between them.
 */
const PART = `
uniform int uTaps;
vec4 draw(vec2 uv) {
  vec2 at = floor(gl_FragCoord.xy);
  vec3 sum = vec3(0.0);
  for (int y = 0; y < 8; y++) {
    if (y >= uTaps) break;
    for (int x = 0; x < 8; x++) {
      if (x >= uTaps) break;
      sum += toLinear(adjusted((at + (vec2(x, y) + 0.5) / float(uTaps)) / vec2(SUBS)).rgb);
    }
  }
  sum /= float(uTaps * uTaps);
  return vec4(dot(sum, vec3(0.2126, 0.7152, 0.0722)), (sum.r - sum.g - sum.b) * 1.6, 0.0, 1.0);
}
`;

/** 64 × 18: each cell's mean luminance (left half) and red signal (right half), from its parts. */
const CELLS = `
uniform sampler2D uParts;
vec4 draw(vec2 uv) {
  ivec2 at = ivec2(gl_FragCoord.xy);
  bool red = at.x >= GRID.x;
  ivec2 first = ivec2(at.x % GRID.x, at.y) * PARTS;
  float sum = 0.0;
  for (int y = 0; y < PARTS; y++) for (int x = 0; x < PARTS; x++) {
    vec4 p = texelFetch(uParts, first + ivec2(x, y), 0);
    sum += red ? p.y : p.x;
  }
  return vec4(sum / float(PARTS * PARTS), 0.0, 0.0, 1.0);
}
`;

/**
 * 256 × 72, per part and signal (luminance left, red right): how far it went back since its last high or low, the size of
 * its last turn (its sign the direction), seconds since it last moved on in it, and since that turn began.
 */
const DETECT = `
uniform sampler2D uParts, uPartsBefore, uBefore;
uniform float uFresh;
vec4 draw(vec2 uv) {
  if (uFresh > 0.5) return vec4(0.0, 0.0, 99.0, 99.0);
  ivec2 at = ivec2(gl_FragCoord.xy);
  bool red = at.x >= SUBS.x;
  ivec2 part = ivec2(at.x % SUBS.x, at.y);
  vec2 now = texelFetch(uParts, part, 0).xy, then = texelFetch(uPartsBefore, part, 0).xy;
  // Red counts from 0 up: below it isn't red at all.
  float g = red ? max(now.y, 0.0) - max(then.y, 0.0) : now.x - then.x;
  vec4 s = texelFetch(uBefore, at, 0);
  float direction = sign(s.y), size = abs(s.y), since = s.z + uStep, turned = s.w + uStep;
  float x = s.x + g;
  if (direction > 0.0 && x > 0.0) {
    size += x;
    if (g >= SLOPE * uStep) since = 0.0;
    x = 0.0;
  } else if (direction < 0.0 && x < 0.0) {
    size -= x;
    if (-g >= SLOPE * uStep) since = 0.0;
    x = 0.0;
  } else if (abs(x) >= CHANGE && (red || now.x - max(x, 0.0) < DARKER)) {
    // Red counts however light the darker side is.
    direction = x > 0.0 ? 1.0 : -1.0;
    size = abs(x);
    since = turned = 0.0;
    x = 0.0;
  }
  return vec4(x, direction * max(size, 0.001), min(since, 99.0), min(turned, 99.0));
}
`;

/**
 * 128 × 18, per cell and signal, what its parts did: left (luminance, then red) its mean change, how many of them
 * turned up recently and the sum of their sizes, how many down; right the sum of those sizes, and whether nearly all
 * of it began to turn up just now, and down.
 */
const GATHER = `
uniform sampler2D uTurns, uParts, uPartsBefore;
vec4 draw(vec2 uv) {
  ivec2 at = ivec2(gl_FragCoord.xy);
  int signal = (at.x / GRID.x) % 2;
  bool right = at.x >= 2 * GRID.x;
  ivec2 cell = ivec2(at.x % GRID.x, at.y) * PARTS;
  float mean = 0.0, up = 0.0, upSize = 0.0, down = 0.0, downSize = 0.0, nowUp = 0.0, nowDown = 0.0;
  for (int y = 0; y < PARTS; y++) for (int x = 0; x < PARTS; x++) {
    ivec2 part = cell + ivec2(x, y);
    vec2 now = texelFetch(uParts, part, 0).xy, then = texelFetch(uPartsBefore, part, 0).xy;
    mean += signal == 1 ? max(now.y, 0.0) - max(then.y, 0.0) : now.x - then.x;
    vec4 p = texelFetch(uTurns, part + ivec2(signal * SUBS.x, 0), 0);
    if (p.z > RECENT) continue;
    // Turns that began just now: one that goes on adds nothing more.
    float begun = p.w <= MOMENT ? 1.0 : 0.0;
    if (p.y > 0.0) {
      up += 1.0;
      upSize += p.y;
      nowUp += begun;
    } else if (p.y < 0.0) {
      down += 1.0;
      downSize -= p.y;
      nowDown += begun;
    }
  }
  float n = float(PARTS * PARTS);
  if (right) return vec4(downSize, nowUp >= float(TOGETHER) ? 1.0 : 0.0, nowDown >= float(TOGETHER) ? 1.0 : 0.0, 1.0);
  return vec4(mean / n, up, upSize, down);
}
`;

/**
 * Per neighborhood (around each cell) and signal: how far its mean went back, the direction it last flashed in, heat.
 * A change counts when the mean moves by at least AREA of the size of its parts' turns that way; cells turning both
 * ways at once over AGAINST of it count too (safety.ts says why).
 */
const AREAS = `
uniform sampler2D uGathered, uBefore;
uniform float uFresh;
vec4 draw(vec2 uv) {
  if (uFresh > 0.5) return vec4(0.0);
  ivec2 at = ivec2(gl_FragCoord.xy);
  int half_ = at.x >= GRID.x ? GRID.x : 0;
  ivec2 size = 2 * REACH + 1;
  ivec2 first = clamp(ivec2(at.x - half_, at.y) - REACH, ivec2(0), GRID - size);
  vec4 left = vec4(0.0), right = vec4(0.0);
  for (int y = first.y; y < first.y + size.y; y++) for (int x = first.x; x < first.x + size.x; x++) {
    left += texelFetch(uGathered, ivec2(x + half_, y), 0);
    right += texelFetch(uGathered, ivec2(x + half_ + 2 * GRID.x, y), 0);
  }
  float n = float(size.x * size.y);
  float up = left.y, upSize = left.z, down = left.w, downSize = right.x;
  vec4 s = texelFetch(uBefore, at, 0);
  float direction = s.y, heat = s.z * exp(-uStep / COOLING);
  float b = s.x + left.x / n;
  if (direction > 0.0 && b > 0.0) b = 0.0;
  else if (direction < 0.0 && b < 0.0) b = 0.0;
  else if (b > 0.0 && up > 0.0 && b >= AREA * max(CHANGE, upSize / up)) {
    direction = 1.0;
    heat += 1.0;
    b = 0.0;
  } else if (b < 0.0 && down > 0.0 && -b >= AREA * max(CHANGE, downSize / down)) {
    direction = -1.0;
    heat += 1.0;
    b = 0.0;
  }
  if (right.y >= AGAINST * n && right.z >= AGAINST * n) heat += 1.0;
  return vec4(b, direction, heat, 1.0);
}
`;

/** With "reduced": how much of the last output each cell's neighborhood needs to keep to change only calmly. */
const CALMED = `
uniform sampler2D uCells, uBefore;
vec4 draw(vec2 uv) {
  ivec2 at = ivec2(gl_FragCoord.xy);
  vec2 now = vec2(0.0), before = vec2(0.0);
  // At the edge the neighborhood moves inside instead of getting smaller.
  ivec2 size = 2 * REACH + 1;
  ivec2 first = clamp(at - REACH, ivec2(0), GRID - size);
  for (int y = first.y; y < first.y + size.y; y++) for (int x = first.x; x < first.x + size.x; x++) {
    now += vec2(texelFetch(uCells, ivec2(x, y), 0).r, texelFetch(uCells, ivec2(x + GRID.x, y), 0).r);
    before += texelFetch(uBefore, ivec2(x, y), 0).yz;
  }
  now /= float(size.x * size.y);
  before /= float(size.x * size.y);
  float most = CALM * uStep;
  return vec4(max(excess(before.x, now.x, most), redExcess(before.y, now.y, most)), 0.0, 0.0, 1.0);
}
`;

/** Per cell: how much of the last output stays, that output's luminance and red signal, seconds left to hold. */
const DECIDE = `
uniform sampler2D uCells, uAreas, uBefore, uCalm;
uniform float uFresh, uReduced;
vec4 draw(vec2 uv) {
  ivec2 at = ivec2(gl_FragCoord.xy);
  vec2 now = vec2(texelFetch(uCells, at, 0).r, texelFetch(uCells, at + ivec2(GRID.x, 0), 0).r);
  if (uFresh > 0.5) return vec4(0.0, now, 0.0);
  vec4 before = texelFetch(uBefore, at, 0);
  float calm = 0.0;
  if (uReduced > 0.5) {
    // Reduced: what the strictest neighborhood this cell is in needs (the edge of a large area would go faster).
    ivec2 size = 2 * REACH + 1;
    ivec2 first = clamp(at - REACH, ivec2(0), GRID - size);
    for (int y = first.y; y < first.y + size.y; y++) for (int x = first.x; x < first.x + size.x; x++) calm = max(calm, texelFetch(uCalm, ivec2(x, y), 0).r);
  }
  float heat = max(texelFetch(uAreas, at, 0).z, texelFetch(uAreas, at + ivec2(GRID.x, 0), 0).z);
  float held = heat > HOT ? HOLD : max(0.0, before.w - uStep);
  float most = RATE * uStep;
  float keep = max(calm, min(1.0, held / RELEASE) * max(excess(before.y, now.x, most), redExcess(before.z, now.y, most)));
  return vec4(keep, mix(now, before.yz, keep), held);
}
`;

/**
 * Each cell's keep, the largest of its own and its neighbors': the picture reads it between the cells, and there it is
 * then never less than either cell needs (or the edge of a held area would let half a cell flash).
 */
const WIDEN = `
uniform sampler2D uKeep;
vec4 draw(vec2 uv) {
  ivec2 at = ivec2(gl_FragCoord.xy);
  float most = 0.0;
  for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) most = max(most, texelFetch(uKeep, clamp(at + ivec2(x, y), ivec2(0), GRID - 1), 0).r);
  return vec4(most, 0.0, 0.0, 1.0);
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
  private part!: Program;
  private cell!: Program;
  private detect!: Program;
  private gather!: Program;
  private areas!: Program;
  private calmed!: Program;
  private decide!: Program;
  private widen!: Program;
  private final!: Program;
  private readonly parts: PingPong;
  private readonly cells: RenderTarget;
  private readonly state: PingPong;
  private readonly gathered: RenderTarget;
  private readonly area: PingPong;
  private readonly calm: RenderTarget;
  private readonly keep: PingPong;
  private readonly wide: RenderTarget;
  private last: PingPong | null = null;
  private fresh = true;

  private constructor(private readonly context: GlContext) {
    this.scope = context.scope("safety");
    const grid = { height: GRID_H, format: "rgba16f", filter: "nearest" } as const;
    this.parts = this.scope.pingPong({ ...grid, width: SUB_W, height: SUB_H });
    this.cells = this.scope.target({ ...grid, width: CELLS_W });
    this.state = this.scope.pingPong({ ...grid, width: SUB_W * 2, height: SUB_H });
    this.gathered = this.scope.target({ ...grid, width: GRID_W * 4 });
    this.area = this.scope.pingPong({ ...grid, width: CELLS_W });
    this.calm = this.scope.target({ ...grid, width: GRID_W });
    this.keep = this.scope.pingPong({ ...grid, width: GRID_W });
    // Linear: the picture reads it between the cells, so held areas have soft borders.
    this.wide = this.scope.target({ ...grid, width: GRID_W, filter: "linear" });
  }

  static async create(context: GlContext): Promise<FinalPass> {
    const pass = new FinalPass(context);
    const before = `${COMMON}${NUMBERS}`;
    const bodies = [PART, CELLS, DETECT, GATHER, AREAS, CALMED, DECIDE, WIDEN, FINAL];
    [pass.part, pass.cell, pass.detect, pass.gather, pass.areas, pass.calmed, pass.decide, pass.widen, pass.final] = await Promise.all(bodies.map((body) => pass.scope.program(body, { before, label: "safety" })));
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
    const { scope, parts, cells, state, gathered, area, calm, keep } = this;
    const limited = safety.flashing !== "full" && !output;
    // Back from "full": what came before isn't what was shown. (Stills for captures go on without touching it.)
    if (safety.flashing === "full") this.fresh = true;
    if (limited) {
      const w = Math.max(1, width >> 1);
      const h = Math.max(1, height >> 1);
      if (!this.last) this.last = scope.pingPong({ width: w, height: h, format: "rgba16f" });
      else if (this.last.read.width !== w || this.last.read.height !== h) {
        scope.resize(this.last.read, w, h);
        scope.resize(this.last.write, w, h);
        this.fresh = true;
      }
      // About one look per two pixels of a part, at most 8 × 8.
      const taps = Math.max(1, Math.min(8, Math.ceil(Math.max(width / SUB_W, height / SUB_H) / 2)));
      this.set(this.part, picture, safety, dt).i("uTaps", taps);
      scope.draw(this.part, parts.write);
      parts.swap();
      this.cell.use().t("uParts", parts.read.texture);
      scope.draw(this.cell, cells);
      const fresh = this.fresh ? 1 : 0;
      this.detect.use().t("uParts", parts.read.texture).t("uPartsBefore", parts.write.texture).t("uBefore", state.read.texture);
      this.detect.f("uFresh", fresh).f("uStep", dt);
      scope.draw(this.detect, state.write);
      state.swap();
      this.gather.use().t("uTurns", state.read.texture).t("uParts", parts.read.texture).t("uPartsBefore", parts.write.texture);
      scope.draw(this.gather, gathered);
      this.areas.use().t("uGathered", gathered.texture).t("uBefore", area.read.texture).f("uFresh", fresh).f("uStep", dt);
      scope.draw(this.areas, area.write);
      area.swap();
      const reduced = safety.flashing === "reduced";
      if (reduced) {
        this.calmed.use().t("uCells", cells.texture).t("uBefore", keep.read.texture).f("uStep", dt);
        scope.draw(this.calmed, calm);
      }
      this.decide.use().t("uCells", cells.texture).t("uAreas", area.read.texture).t("uBefore", keep.read.texture).t("uCalm", calm.texture);
      this.decide.f("uFresh", fresh).f("uStep", dt).f("uReduced", reduced ? 1 : 0);
      scope.draw(this.decide, keep.write);
      keep.swap();
      this.widen.use().t("uKeep", keep.read.texture);
      scope.draw(this.widen, this.wide);
      this.fresh = false;
    }
    const { gl } = this.context;
    this.set(this.final, picture, safety, dt).f("uLimited", limited ? 1 : 0);
    if (limited) this.final.t("uKeep", this.wide.texture).t("uLast", this.last!.read.texture);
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
