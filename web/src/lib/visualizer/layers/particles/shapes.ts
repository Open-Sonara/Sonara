/**
 * What one particle looks like, as a function of a place in its square: opacity, and how far its color goes towards
 * white (hot centers, the pale foot of a petal). The same formulas twice: here for the sprites of Canvas 2D, and as
 * GLSL for WebGL, so both backends draw the same particles. Units: the particle's radius is 1, the square reaches to
 * ±`reachOf(shape, glow)`.
 */

export const SHAPES = ["dot", "ring", "spark", "petal", "snow", "star", "image", "cover"] as const;
export type ShapeId = (typeof SHAPES)[number];

/** How far the drawn square reaches beyond the radius: room for the glow. */
export function reachOf(shape: number, glow: number): number {
  return shape === 3 || shape >= 6 ? 1 : 1 + 2.5 * glow;
}

const smoothstep = (a: number, b: number, x: number) => {
  const t = Math.max(0, Math.min(1, (x - a) / (b - a)));
  return t * t * (3 - 2 * t);
};

/** Distance from p to the segment a→b. */
function segment(px: number, py: number, ax: number, ay: number, bx: number, by: number): number {
  const ux = bx - ax;
  const uy = by - ay;
  const t = Math.max(0, Math.min(1, ((px - ax) * ux + (py - ay) * uy) / (ux * ux + uy * uy)));
  return Math.hypot(px - ax - ux * t, py - ay - uy * t);
}

/** A cherry petal from its foot (x −1) to its notched tip (x 1): distance to the outline, < 0 inside. */
export function petalDistance(x: number, y: number): number {
  const body = Math.abs(y) - (0.07 + 0.55 * Math.pow(Math.max(0, Math.min(1, (x + 1) / 1.35)), 0.85));
  const tip = Math.hypot(x - 0.35, y) - 0.62;
  let d = x < 0.35 ? Math.min(Math.max(body, -1 - x), tip) : tip;
  d = Math.max(d, 0.17 - Math.hypot(x - 1.02, y));
  return d;
}

/** Six arms with two side branches each. */
export function snowDistance(x: number, y: number): number {
  const r = Math.hypot(x, y);
  let a = Math.atan2(y, x);
  const sector = Math.PI / 3;
  a = a - sector * Math.round(a / sector);
  const qx = r * Math.cos(a);
  const qy = Math.abs(r * Math.sin(a));
  const arm = segment(qx, qy, 0, 0, 0.88, 0);
  const branch = Math.min(segment(qx, qy, 0.42, 0, 0.62, 0.22), segment(qx, qy, 0.64, 0, 0.78, 0.13));
  return Math.min(arm, branch);
}

/**
 * Opacity (0–1) and whiteness (0–1) at (x, y), into `out`. `aa`: one pixel in these units, for soft edges.
 */
export function shapeAt(shape: number, x: number, y: number, glow: number, aa: number, out: Float32Array): void {
  const d = Math.hypot(x, y);
  const reach = reachOf(shape, glow);
  const fall = Math.max(0, 1 - d / reach);
  const halo = glow * 0.55 * Math.exp((-d * d) / (0.25 * reach * reach)) * fall;
  let alpha = 0;
  let white = 0;
  switch (shape) {
    case 1:
      alpha = 1 - smoothstep(0.1, 0.22 + aa, Math.abs(d - 0.75));
      alpha += halo * 0.6;
      break;
    case 2: {
      const core = Math.exp(-d * d * 4.5);
      alpha = core * 1.2 + halo;
      white = Math.exp(-d * d * 12) * 0.65;
      break;
    }
    case 3: {
      alpha = 1 - smoothstep(-aa, aa, petalDistance(x, y));
      // Pale at the foot, a faint line down the middle.
      const t = (x + 1) / 2;
      white = 0.6 * (1 - t) * (1 - t) + 0.12 * Math.exp(-(y * y) / 0.002) * (t < 0.8 ? 1 : 0);
      break;
    }
    case 4: {
      const arms = 1 - smoothstep(0.045, 0.075 + aa, snowDistance(x, y));
      alpha = arms + Math.exp(-d * d * 30) * 0.8 + halo * 0.45;
      white = 0.55;
      break;
    }
    case 5: {
      const rays = Math.exp(-(x * x * 70 + y * y * 1.1)) + Math.exp(-(y * y * 70 + x * x * 1.1));
      const core = Math.exp(-d * d * 9);
      alpha = core + rays * 0.75 + halo * 0.5;
      white = core * 0.6;
      break;
    }
    case 6:
    case 7: {
      // A piece of a picture: a square with a soft edge.
      const edge = Math.max(Math.abs(x), Math.abs(y));
      alpha = 1 - smoothstep(0.86, 1, edge);
      break;
    }
    default: {
      const core = 1 - smoothstep(0.3, 1, d);
      alpha = core + halo;
      white = core * core * 0.18;
    }
  }
  out[0] = Math.min(1, Math.max(0, alpha));
  out[1] = Math.min(1, white);
}

/** The same in GLSL: `vec2 shapeAt(int shape, vec2 p, float glow, float aa)` → opacity, whiteness. */
export const SHAPES_GLSL = `
float reachOf(int shape, float glow) { return shape == 3 || shape >= 6 ? 1.0 : 1.0 + 2.5 * glow; }
float segmentDistance(vec2 p, vec2 a, vec2 b) {
  vec2 u = b - a;
  float t = clamp(dot(p - a, u) / dot(u, u), 0.0, 1.0);
  return length(p - a - u * t);
}
float petalDistance(vec2 p) {
  float body = abs(p.y) - (0.07 + 0.55 * pow(clamp((p.x + 1.0) / 1.35, 0.0, 1.0), 0.85));
  float tip = length(p - vec2(0.35, 0.0)) - 0.62;
  float d = p.x < 0.35 ? min(max(body, -1.0 - p.x), tip) : tip;
  return max(d, 0.17 - length(p - vec2(1.02, 0.0)));
}
float snowDistance(vec2 p) {
  float r = length(p);
  float a = atan(p.y, p.x);
  float sector = PI / 3.0;
  a = a - sector * floor(a / sector + 0.5);
  vec2 q = vec2(r * cos(a), abs(r * sin(a)));
  float arm = segmentDistance(q, vec2(0.0), vec2(0.88, 0.0));
  float branch = min(segmentDistance(q, vec2(0.42, 0.0), vec2(0.62, 0.22)), segmentDistance(q, vec2(0.64, 0.0), vec2(0.78, 0.13)));
  return min(arm, branch);
}
vec2 shapeAt(int shape, vec2 p, float glow, float aa) {
  float d = length(p);
  float reach = reachOf(shape, glow);
  float halo = glow * 0.55 * exp(-d * d / (0.25 * reach * reach)) * max(0.0, 1.0 - d / reach);
  float alpha = 0.0;
  float white = 0.0;
  if (shape == 1) {
    alpha = 1.0 - smoothstep(0.1, 0.22 + aa, abs(d - 0.75)) + halo * 0.6;
  } else if (shape == 2) {
    alpha = exp(-d * d * 4.5) * 1.2 + halo;
    white = exp(-d * d * 12.0) * 0.65;
  } else if (shape == 3) {
    alpha = 1.0 - smoothstep(-aa, aa, petalDistance(p));
    float t = (p.x + 1.0) / 2.0;
    white = 0.6 * (1.0 - t) * (1.0 - t) + 0.12 * exp(-(p.y * p.y) / 0.002) * step(t, 0.8);
  } else if (shape == 4) {
    alpha = 1.0 - smoothstep(0.045, 0.075 + aa, snowDistance(p)) + exp(-d * d * 30.0) * 0.8 + halo * 0.45;
    white = 0.55;
  } else if (shape == 5) {
    float rays = exp(-(p.x * p.x * 70.0 + p.y * p.y * 1.1)) + exp(-(p.y * p.y * 70.0 + p.x * p.x * 1.1));
    float core = exp(-d * d * 9.0);
    alpha = core + rays * 0.75 + halo * 0.5;
    white = core * 0.6;
  } else if (shape >= 6) {
    alpha = 1.0 - smoothstep(0.86, 1.0, max(abs(p.x), abs(p.y)));
  } else {
    float core = 1.0 - smoothstep(0.3, 1.0, d);
    alpha = core + halo;
    white = core * core * 0.18;
  }
  return vec2(clamp(alpha, 0.0, 1.0), min(white, 1.0));
}
`;
