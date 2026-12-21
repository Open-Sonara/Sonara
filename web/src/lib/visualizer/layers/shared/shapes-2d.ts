/** Draws the lists of shapes.ts on a 2D canvas. Looks like shapes-gl.ts as far as strokes and fills can. */
import { BOX, POINT, type Boxes, type BoxLook, type Floor, type Ground, type LineLook, type Path } from "./shapes";

/** A gradient as the painters read it (`GradientTable`, or a layer's own list of colors). */
export interface Colors {
  css(t: number): string;
  /** Counts the changes (`GradientTable`); without it nothing made from the colors is kept. */
  readonly version?: number;
}

const STOPS = 12;

/** Quarter pixels: whole numbers reach the canvas without a new object for each, and a quarter pixel is fine enough. */
const SUB = 4;

interface KeptStyle {
  gradient: CanvasGradient | null;
  colors: Colors | null;
  version: number;
  key: Float64Array;
}
/** One gradient along the height per canvas: it only changes with the ground or the colors. */
const keptStyles = new WeakMap<CanvasRenderingContext2D, KeptStyle>();

/** Colors along the height: the same for all bars that stand on `ground`. */
export function heightStyle(ctx: CanvasRenderingContext2D, ground: Ground, colors: Colors): CanvasGradient {
  let kept = keptStyles.get(ctx);
  if (!kept) keptStyles.set(ctx, (kept = { gradient: null, colors: null, version: -1, key: new Float64Array(7) }));
  const { key } = kept;
  const kind = ground.kind === "ring" ? 2 : ground.kind === "x" ? 1 : 0;
  const version = colors.version ?? -1;
  if (
    kept.gradient &&
    version >= 0 &&
    kept.colors === colors &&
    kept.version === version &&
    key[0] === kind &&
    key[1] === ground.foot &&
    key[2] === ground.way &&
    key[3] === ground.cx &&
    key[4] === ground.cy &&
    key[5] === ground.radius &&
    key[6] === ground.full
  )
    return kept.gradient;
  key[0] = kind;
  key[1] = ground.foot;
  key[2] = ground.way;
  key[3] = ground.cx;
  key[4] = ground.cy;
  key[5] = ground.radius;
  key[6] = ground.full;
  kept.colors = colors;
  kept.version = version;
  kept.gradient = alongHeight(ctx, ground, (h) => colors.css(h));
  return kept.gradient;
}

/** Transparent at the foot, solid at full height. */
export function fadeStyle(ctx: CanvasRenderingContext2D, ground: Ground, fade: number): CanvasGradient {
  return alongHeight(ctx, ground, (h) => `rgba(0,0,0,${(1 - fade * (1 - h)).toFixed(3)})`);
}

function alongHeight(ctx: CanvasRenderingContext2D, ground: Ground, color: (h: number) => string): CanvasGradient {
  const { kind, foot, way, cx, cy, radius } = ground;
  const full = Math.max(1, ground.full);
  let gradient: CanvasGradient;
  // `low` and `high`: heights at both ends of the gradient; both sides of a line go from 1 over 0 to 1.
  let low = way === 0 ? -1 : 0;
  let high = 1;
  if (kind === "ring") {
    const outer = way < 0 ? radius : radius + full;
    const inner = Math.max(0, way > 0 ? radius : radius - full);
    gradient = ctx.createRadialGradient(cx, cy, inner, cx, cy, Math.max(inner + 0.5, outer));
    if (way < 0) [low, high] = [(radius - inner) / full, 0];
    else if (way === 0) low = -(radius - inner) / full;
  } else {
    const from = way === 0 ? foot - full : foot;
    const to = way === 0 ? foot + full : foot + way * full;
    gradient = kind === "x" ? ctx.createLinearGradient(0, from, 0, to) : ctx.createLinearGradient(from, 0, to, 0);
  }
  const steps = way === 0 ? STOPS * 2 : STOPS;
  for (let i = 0; i <= steps; i += 1) gradient.addColorStop(i / steps, color(Math.min(1, Math.abs(low + ((high - low) * i) / steps))));
  return gradient;
}

/** The colors of a line's own points along its way (left to right, bottom to top, around). */
export function alongStyle(ctx: CanvasRenderingContext2D, ground: Ground, path: Path, colors: Colors, size: { width: number; height: number }): CanvasGradient | string {
  const { data, count } = path;
  if (count < 2) return colors.css(0);
  let gradient: CanvasGradient;
  if (ground.kind === "ring") {
    if (typeof ctx.createConicGradient !== "function") return colors.css(0.5);
    gradient = ctx.createConicGradient(Math.atan2(data[1] - ground.cy, data[0] - ground.cx), ground.cx, ground.cy);
  } else gradient = ground.kind === "x" ? ctx.createLinearGradient(0, 0, size.width, 0) : ctx.createLinearGradient(0, size.height, 0, 0);
  for (let i = 0; i <= STOPS * 2; i += 1) gradient.addColorStop(i / (STOPS * 2), colors.css(data[Math.round((i / (STOPS * 2)) * (count - 1)) * POINT + 2]));
  return gradient;
}

const corners: [number, number, number, number] = [0, 0, 0, 0];

/** A point of a turned bar in whole quarter pixels: `u` across the bar, `v` along it. */
function turnedX(x: number, dx: number, dy: number, u: number, v: number): number {
  return Math.round((x - dy * u + dx * v) * SUB);
}
function turnedY(y: number, dx: number, dy: number, u: number, v: number): number {
  return Math.round((y + dx * u + dy * v) * SUB);
}

/** Fills the path in pixels again: a gradient is placed by the transform at the time of filling. */
function fillPath(ctx: CanvasRenderingContext2D, plain: boolean): void {
  if (plain) ctx.fill();
  else {
    ctx.scale(SUB, SUB);
    ctx.fill();
    ctx.scale(1 / SUB, 1 / SUB);
  }
}

/** `byHeight`: the style from `heightStyle`, or null for each bar's own color. Blocks are cut out by `cutBlocks` afterwards. */
export function drawBoxes(ctx: CanvasRenderingContext2D, boxes: Boxes, colors: Colors, accent: string, byHeight: CanvasGradient | null): void {
  const { data, count } = boxes;
  if (count === 0) return;
  let alphaNow = -1;
  let styleNow: CanvasGradient | string | null = null;
  ctx.save();
  ctx.scale(1 / SUB, 1 / SUB);
  for (let i = 0; i < count; i += 1) {
    const at = i * BOX;
    const x = data[at];
    const y = data[at + 1];
    const dx = data[at + 2];
    const dy = data[at + 3];
    const half = data[at + 4];
    const from = data[at + 5];
    const to = data[at + 6];
    const color = data[at + 8];
    const alpha = data[at + 9];
    if (alpha <= 0 || to <= from) continue;
    if (alpha !== alphaNow) ctx.globalAlpha = alphaNow = alpha;
    const style = color < -0.5 ? accent : (byHeight ?? colors.css(color));
    if (style !== styleNow) ctx.fillStyle = styleNow = style;
    const plain = typeof style === "string";
    const r = Math.min(Math.abs(data[at + 7]), half, (to - from) / 2);
    const foot = data[at + 7] < 0 ? 0 : r;
    if (Math.abs(dx) < 1e-6 || Math.abs(dy) < 1e-6) {
      // Upright bars are most of them: no path when the ends are square.
      const a = dx ? x + dx * (dx > 0 ? from : to) : x - half;
      const b = dy ? y + dy * (dy > 0 ? from : to) : y - half;
      const left = Math.round(a * SUB);
      const top = Math.round(b * SUB);
      const width = Math.round((a + (dx ? to - from : half * 2)) * SUB) - left;
      const height = Math.round((b + (dy ? to - from : half * 2)) * SUB) - top;
      if (r < 0.75 && plain) {
        ctx.fillRect(left, top, width, height);
        continue;
      }
      ctx.beginPath();
      if (r < 0.75) {
        ctx.rect(left, top, width, height);
        fillPath(ctx, plain);
        continue;
      }
      const round = Math.round(r * SUB);
      const square = Math.round(foot * SUB);
      // Top left, top right, bottom right, bottom left.
      corners[0] = dx > 0 || dy > 0 ? square : round;
      corners[1] = dx < 0 || dy > 0 ? square : round;
      corners[2] = dx < 0 || dy < 0 ? square : round;
      corners[3] = dx > 0 || dy < 0 ? square : round;
      ctx.roundRect(left, top, width, height, corners);
      fillPath(ctx, plain);
      continue;
    }
    // A turned bar: its corners are placed one by one, as a transform would take numbers that are not whole.
    ctx.beginPath();
    if (r < 0.75) {
      ctx.moveTo(turnedX(x, dx, dy, -half, from), turnedY(y, dx, dy, -half, from));
      ctx.lineTo(turnedX(x, dx, dy, half, from), turnedY(y, dx, dy, half, from));
      ctx.lineTo(turnedX(x, dx, dy, half, to), turnedY(y, dx, dy, half, to));
      ctx.lineTo(turnedX(x, dx, dy, -half, to), turnedY(y, dx, dy, -half, to));
    } else {
      const round = Math.round(r * SUB);
      const square = Math.round(foot * SUB);
      ctx.moveTo(turnedX(x, dx, dy, 0, from), turnedY(y, dx, dy, 0, from));
      ctx.arcTo(turnedX(x, dx, dy, half, from), turnedY(y, dx, dy, half, from), turnedX(x, dx, dy, half, to), turnedY(y, dx, dy, half, to), square);
      ctx.arcTo(turnedX(x, dx, dy, half, to), turnedY(y, dx, dy, half, to), turnedX(x, dx, dy, -half, to), turnedY(y, dx, dy, -half, to), round);
      ctx.arcTo(turnedX(x, dx, dy, -half, to), turnedY(y, dx, dy, -half, to), turnedX(x, dx, dy, -half, from), turnedY(y, dx, dy, -half, from), round);
      ctx.arcTo(turnedX(x, dx, dy, -half, from), turnedY(y, dx, dy, -half, from), turnedX(x, dx, dy, half, from), turnedY(y, dx, dy, half, from), square);
    }
    ctx.closePath();
    fillPath(ctx, plain);
  }
  ctx.restore();
  ctx.globalAlpha = 1;
}

/** Turns solid bars into blocks: cuts the gaps out, in rows or rings. */
export function cutBlocks(ctx: CanvasRenderingContext2D, ground: Ground, look: BoxLook, size: { width: number; height: number }): void {
  if (look.block <= 0) return;
  ctx.globalCompositeOperation = "destination-out";
  ctx.fillStyle = ctx.strokeStyle = "#000";
  ctx.lineWidth = look.gap;
  const rows = Math.min(200, Math.ceil(ground.full / look.block) + 1);
  for (let side = -1; side <= 1; side += 2) {
    if (ground.way !== 0 && ground.way !== side) continue;
    for (let i = 1; i <= rows; i += 1) {
      const to = i * look.block;
      if (ground.kind === "ring") {
        const r = ground.radius + side * (to - look.gap / 2);
        if (r <= 0) break;
        ctx.beginPath();
        ctx.arc(ground.cx, ground.cy, r, 0, Math.PI * 2);
        ctx.stroke();
        continue;
      }
      const at = ground.foot + side * to - (side > 0 ? look.gap : 0);
      if (ground.kind === "x") ctx.fillRect(0, at, size.width, look.gap);
      else ctx.fillRect(at, 0, look.gap, size.height);
    }
  }
  ctx.globalCompositeOperation = "source-over";
}

/** Points of a glow at most: it is soft, so a coarser line does, and wide strokes cost by their length and joins. */
const GLOW_POINTS = 240;

/** Every `stride`th point, and the last one. */
function trace(ctx: CanvasRenderingContext2D, path: Path, stride = 1): void {
  const { data, count } = path;
  ctx.beginPath();
  // The points are fixed where they are added; the transform is put back before anything is drawn.
  ctx.save();
  ctx.scale(1 / SUB, 1 / SUB);
  ctx.moveTo(Math.round(data[0] * SUB), Math.round(data[1] * SUB));
  for (let i = stride; i < count; i += stride) ctx.lineTo(Math.round(data[i * POINT] * SUB), Math.round(data[i * POINT + 1] * SUB));
  const last = count - 1;
  if (last % stride !== 0) ctx.lineTo(Math.round(data[last * POINT] * SUB), Math.round(data[last * POINT + 1] * SUB));
  ctx.restore();
}

export function drawLine(ctx: CanvasRenderingContext2D, path: Path, look: LineLook, style: CanvasGradient | string): void {
  if (path.count < 2) return;
  ctx.strokeStyle = style;
  ctx.lineJoin = ctx.lineCap = "round";
  if (look.glow > 0.02 && look.reach > 0) {
    // Three wide, faint strokes add up to a soft light.
    trace(ctx, path, Math.max(1, Math.ceil(path.count / GLOW_POINTS)));
    ctx.globalAlpha = Math.min(1, look.alpha * look.glow * 0.13);
    for (let i = 3; i >= 1; i -= 1) {
      ctx.lineWidth = Math.max(1, look.width) + look.reach * i * 0.7;
      ctx.stroke();
    }
  }
  trace(ctx, path);
  ctx.lineWidth = Math.max(1, look.width);
  ctx.globalAlpha = look.alpha;
  ctx.stroke();
  ctx.globalAlpha = 1;
}

/** The surface between two lines (points of `strip` alternate between them). */
export function drawArea(ctx: CanvasRenderingContext2D, strip: Path, alpha: number, style: CanvasGradient | string): void {
  const { data, count } = strip;
  if (count < 4) return;
  ctx.beginPath();
  ctx.save();
  ctx.scale(1 / SUB, 1 / SUB);
  ctx.moveTo(Math.round(data[0] * SUB), Math.round(data[1] * SUB));
  for (let i = 2; i < count; i += 2) ctx.lineTo(Math.round(data[i * POINT] * SUB), Math.round(data[i * POINT + 1] * SUB));
  for (let i = count - (count % 2 ? 2 : 1); i > 0; i -= 2) ctx.lineTo(Math.round(data[i * POINT] * SUB), Math.round(data[i * POINT + 1] * SUB));
  ctx.closePath();
  ctx.restore();
  ctx.globalAlpha = alpha;
  ctx.fillStyle = style;
  ctx.fill();
  ctx.globalAlpha = 1;
}

/** Makes what is there transparent towards the foot. Draw what should stay solid afterwards. */
export function fadeToFoot(ctx: CanvasRenderingContext2D, ground: Ground, fade: number, size: { width: number; height: number }): void {
  if (fade <= 0) return;
  ctx.globalCompositeOperation = "destination-in";
  ctx.fillStyle = fadeStyle(ctx, ground, fade);
  // Only where the gradient changes: beyond its full end nothing would change, beyond the foot nothing is drawn yet.
  const { kind, foot, way, cx, cy, radius } = ground;
  const full = Math.max(1, ground.full);
  if (kind === "ring") {
    const outer = Math.ceil(radius + full + 1);
    ctx.fillRect(Math.floor(cx - outer), Math.floor(cy - outer), outer * 2, outer * 2);
  } else {
    const from = Math.floor(way > 0 ? foot : foot - full) - 1;
    const to = Math.ceil(way < 0 ? foot : foot + full) + 1;
    if (kind === "x") ctx.fillRect(0, from, size.width, to - from);
    else ctx.fillRect(from, 0, to - from, size.height);
  }
  ctx.globalCompositeOperation = "source-over";
}

/** The mirror image below the floor, from what is on the canvas above it. */
export function reflect(ctx: CanvasRenderingContext2D, floor: Floor, size: { width: number; height: number }): void {
  const { y, strength, depth } = floor;
  if (strength <= 0 || y >= size.height) return;
  const height = Math.min(size.height - y, depth);
  ctx.save();
  ctx.beginPath();
  ctx.rect(0, y, size.width, size.height - y);
  ctx.clip();
  ctx.translate(0, 2 * y);
  ctx.scale(1, -1);
  ctx.globalAlpha = strength;
  ctx.drawImage(ctx.canvas, 0, 0);
  ctx.restore();
  ctx.save();
  ctx.beginPath();
  ctx.rect(0, y, size.width, size.height - y);
  ctx.clip();
  const gradient = ctx.createLinearGradient(0, y, 0, y + height);
  gradient.addColorStop(0, "#000");
  gradient.addColorStop(1, "transparent");
  ctx.globalCompositeOperation = "destination-in";
  ctx.fillStyle = gradient;
  ctx.fillRect(0, y, size.width, size.height - y);
  ctx.restore();
}
