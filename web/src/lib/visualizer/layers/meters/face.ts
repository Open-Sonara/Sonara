/** The instrument with a needle: everything that stands still is drawn once, the needle between the face and its glass. */
import { luminance, readableOn, toCss } from "../../scene/color";
import { deflection, VU_MARKS } from "./model";

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface FaceLook {
  face: ArrayLike<number>;
  ink: ArrayLike<number>;
  needle: ArrayLike<number>;
  zone: ArrayLike<number>;
  frame: ArrayLike<number>;
  lamp: number;
  numbers: boolean;
  /** "Left", or empty. */
  name: string;
  /** "0 VU = −12 dBFS", or empty. */
  note: string;
  fonts: { display: string; body: string };
}

/** Half of the way a needle swings. */
const SWING = (47 * Math.PI) / 180;
const angleOf = (d: number): number => -SWING + 2 * SWING * d;

/** The face inside the frame. */
export function innerOf(box: Box): Box {
  const edge = box.height * 0.055;
  return { x: box.x + edge, y: box.y + edge, width: box.width - 2 * edge, height: box.height - 2 * edge };
}
const pivotOf = (b: Box) => ({ x: b.x + b.width / 2, y: b.y + b.height * 1.06, r: b.height * 0.83 });

function mix(a: ArrayLike<number>, b: ArrayLike<number>, t: number, alpha = 1): string {
  return toCss([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t, 1], alpha);
}
const WHITE = [1, 1, 1];
const BLACK = [0, 0, 0];

export function drawFace(ctx: CanvasRenderingContext2D, box: Box, look: FaceLook): void {
  const { face, zone, frame, lamp, fonts } = look;
  const b = innerOf(box);
  const { x, y, r } = pivotOf(b);
  const h = b.height;
  const dark = luminance(face) < 0.18;
  const ink = readableOn(look.ink, face, 5);
  const loud = readableOn(zone, face, dark ? 3 : 2.4);
  const round = box.height * 0.075;

  // The frame, standing a little in front, with the lamp's light on what is around it.
  ctx.save();
  ctx.shadowColor = mix(face, face, 0, 0.42 * lamp);
  ctx.shadowBlur = box.height * 0.16;
  ctx.fillStyle = toCss(frame);
  ctx.beginPath();
  ctx.roundRect(box.x, box.y, box.width, box.height, round);
  ctx.fill();
  ctx.restore();
  const metal = ctx.createLinearGradient(0, box.y, 0, box.y + box.height);
  metal.addColorStop(0, mix(frame, WHITE, 0.24));
  metal.addColorStop(0.04, mix(frame, WHITE, 0.1));
  metal.addColorStop(0.5, toCss(frame));
  metal.addColorStop(1, mix(frame, BLACK, 0.45));
  ctx.fillStyle = metal;
  ctx.beginPath();
  ctx.roundRect(box.x, box.y, box.width, box.height, round);
  ctx.fill();
  ctx.strokeStyle = "rgba(255,255,255,0.10)";
  ctx.lineWidth = Math.max(1, box.height * 0.003);
  ctx.stroke();

  ctx.save();
  ctx.beginPath();
  ctx.roundRect(b.x, b.y, b.width, b.height, round * 0.55);
  ctx.clip();
  // The face, lit from below by a lamp behind it.
  const low = 0.42 - 0.34 * lamp;
  const light = ctx.createRadialGradient(x, b.y + h * 0.95, h * 0.05, x, b.y + h * 0.86, b.width * 0.72);
  light.addColorStop(0, mix(face, WHITE, 0.5 * lamp));
  light.addColorStop(0.3, mix(face, WHITE, 0.16 * lamp));
  light.addColorStop(0.62, mix(face, BLACK, low * 0.55));
  light.addColorStop(1, mix(face, BLACK, low + 0.3));
  ctx.fillStyle = light;
  ctx.fillRect(b.x, b.y, b.width, h);

  const at = (d: number, radius: number): [number, number] => {
    const a = angleOf(d);
    return [x + Math.sin(a) * radius, y - Math.cos(a) * radius];
  };
  const tick = (d: number, from: number, to: number, width: number, color: string) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.beginPath();
    ctx.moveTo(...at(d, from));
    ctx.lineTo(...at(d, to));
    ctx.stroke();
  };
  const arc = (from: number, to: number, radius: number, width: number, color: string) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.beginPath();
    ctx.arc(x, y, radius, angleOf(from) - Math.PI / 2, angleOf(to) - Math.PI / 2);
    ctx.stroke();
  };
  const inkCss = toCss(ink);
  const loudCss = toCss(loud);
  const zero = deflection(0);
  const line = h * 0.008;
  arc(deflection(-20), zero, r, line, inkCss);
  arc(zero, 1, r + h * 0.012, h * 0.034, loudCss);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font = `600 ${h * 0.074}px ${fonts.body}`;
  for (const { vu, text } of VU_MARKS) {
    const d = deflection(vu);
    const color = vu > 0 ? loudCss : inkCss;
    tick(d, r, r + h * (vu >= 0 || vu === -20 || vu === -10 || vu === -5 ? 0.062 : 0.045), line * 1.4, color);
    if (!look.numbers || vu === -2 || vu === -1) continue;
    ctx.fillStyle = color;
    ctx.fillText(text, ...at(d, r + h * 0.107));
  }
  for (const vu of [-15, -8.5, -6, -4, -1.5, -0.5, 0.5, 1.5, 2.5]) tick(deflection(vu), r, r + h * 0.028, line, vu > 0 ? loudCss : inkCss);
  // Parts of the voltage at 0 VU, as on a broadcaster's meter.
  const small = mix(ink, face, 0.35);
  for (let k = 0; k <= 10; k += 1) tick((zero * k) / 10, r - h * (k % 2 ? 0.045 : 0.06), r - h * 0.03, line, small);
  if (look.numbers) {
    ctx.font = `500 ${h * 0.044}px ${fonts.body}`;
    ctx.fillStyle = small;
    for (let k = 0; k <= 10; k += 2) ctx.fillText(k === 10 ? "100 %" : String(k * 10), ...at((zero * k) / 10, r - h * 0.092));
    ctx.font = `700 ${h * 0.13}px ${fonts.display}`;
    ctx.fillStyle = inkCss;
    ctx.fillText("VU", x, b.y + h * 0.6);
  }
  ctx.font = `500 ${h * 0.05}px ${fonts.body}`;
  ctx.fillStyle = small;
  ctx.textBaseline = "alphabetic";
  if (look.name) {
    ctx.textAlign = "left";
    ctx.fillText(look.name, b.x + h * 0.07, b.y + h * 0.935);
  }
  if (look.note) {
    ctx.textAlign = "right";
    ctx.fillText(look.note, b.x + b.width - h * 0.07, b.y + h * 0.935);
  }

  // The frame's shadow on the face.
  for (const [x1, y1, reach, alpha] of [[b.x, b.y, h * 0.13, 0.42], [b.x, b.y, h * 0.03, 0.4]] as const) {
    const shade = ctx.createLinearGradient(0, y1, 0, y1 + reach);
    shade.addColorStop(0, `rgba(0,0,0,${alpha})`);
    shade.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = shade;
    ctx.fillRect(x1, y1, b.width, reach);
  }
  for (const side of [-1, 1]) {
    const from = side < 0 ? b.x : b.x + b.width;
    const shade = ctx.createLinearGradient(from, 0, from - side * h * 0.06, 0);
    shade.addColorStop(0, "rgba(0,0,0,0.28)");
    shade.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = shade;
    ctx.fillRect(side < 0 ? b.x : b.x + b.width - h * 0.06, b.y, h * 0.06, h);
  }
  ctx.restore();
}

/** The glass and the cover of the needle's axis, in front of the needle. */
export function drawGlass(ctx: CanvasRenderingContext2D, box: Box, look: FaceLook): void {
  const b = innerOf(box);
  const { x } = pivotOf(b);
  const h = b.height;
  ctx.save();
  ctx.beginPath();
  ctx.roundRect(b.x, b.y, b.width, h, box.height * 0.041);
  ctx.clip();
  const cover = ctx.createLinearGradient(0, b.y + h * 0.86, 0, b.y + h);
  cover.addColorStop(0, mix(look.frame, WHITE, 0.2));
  cover.addColorStop(0.12, mix(look.frame, WHITE, 0.07));
  cover.addColorStop(1, mix(look.frame, BLACK, 0.4));
  ctx.shadowColor = "rgba(0,0,0,0.45)";
  ctx.shadowBlur = h * 0.03;
  ctx.fillStyle = cover;
  ctx.beginPath();
  ctx.ellipse(x, b.y + h * 1.04, h * 0.27, h * 0.17, 0, 0, Math.PI * 2);
  ctx.fill();
  ctx.shadowBlur = 0;
  // A window somewhere in the room.
  const shine = ctx.createLinearGradient(b.x, b.y, b.x + b.width * 0.55, b.y + h * 0.9);
  shine.addColorStop(0, "rgba(255,255,255,0.17)");
  shine.addColorStop(0.42, "rgba(255,255,255,0.05)");
  shine.addColorStop(0.425, "rgba(255,255,255,0)");
  ctx.fillStyle = shine;
  ctx.fillRect(b.x, b.y, b.width, h);
  ctx.restore();
}

/** The needle at a place of its way (0–1), with its shadow on the face. */
/** Quarter pixels: whole numbers reach the canvas without a new object for each. */
const SUB = 4;

/** One stroke of the needle from `foot` to `tip` (px from the axis), in whole quarter pixels. */
function needleStroke(ctx: CanvasRenderingContext2D, x: number, y: number, sin: number, cos: number, foot: number, tip: number, width: number): void {
  ctx.lineWidth = width;
  ctx.beginPath();
  ctx.save();
  ctx.scale(1 / SUB, 1 / SUB);
  ctx.moveTo(Math.round((x + sin * foot) * SUB), Math.round((y - cos * foot) * SUB));
  ctx.lineTo(Math.round((x + sin * tip) * SUB), Math.round((y - cos * tip) * SUB));
  ctx.restore();
  ctx.stroke();
}

export function drawNeedle(ctx: CanvasRenderingContext2D, box: Box, d: number, color: string): void {
  // As innerOf and pivotOf, without new objects in each frame.
  const edge = box.height * 0.055;
  const h = box.height - 2 * edge;
  const x = box.x + box.width / 2;
  const y = box.y + edge + h * 1.06;
  const r = h * 0.83;
  const a = angleOf(Math.max(-0.02, d));
  const sin = Math.sin(a);
  const cos = Math.cos(a);
  const tip = r + h * 0.03;
  const foot = h * 0.1;
  ctx.save();
  ctx.beginPath();
  ctx.rect(Math.round(box.x + edge), Math.round(box.y + edge), Math.round(box.width - 2 * edge), Math.round(h));
  ctx.clip();
  ctx.lineCap = "round";
  for (let pass = 0; pass < 2; pass += 1) {
    const shadow = pass === 0;
    const ox = shadow ? x + h * 0.014 : x;
    const oy = shadow ? y + h * 0.02 : y;
    ctx.strokeStyle = shadow ? "rgba(0,0,0,0.2)" : color;
    // Thicker towards the axis.
    needleStroke(ctx, ox, oy, sin, cos, foot, tip, Math.round(h * (shadow ? 0.014 : 0.0085) * SUB) / SUB);
    needleStroke(ctx, ox, oy, sin, cos, foot, r * 0.5, Math.round(h * (shadow ? 0.022 : 0.016) * SUB) / SUB);
  }
  ctx.restore();
}

/** Places for `count` instruments in a picture: next to each other or one above the other, whatever is larger. */
export function placeFaces(count: number, width: number, height: number): Box[] {
  const ASPECT = 1.52;
  const gap = 0.07;
  const across = (columns: number) => {
    const rows = Math.ceil(count / columns);
    return Math.min((width * 0.92) / (columns + gap * (columns - 1)), ((height * 0.86) / (rows + gap * 1.4 * (rows - 1))) * ASPECT);
  };
  const columns = count > 1 && across(count) >= across(1) ? count : 1;
  const rows = Math.ceil(count / columns);
  const w = across(columns);
  const h = w / ASPECT;
  const left = (width - w * (columns + gap * (columns - 1))) / 2;
  const top = (height - h * (rows + gap * 1.4 * (rows - 1))) / 2;
  return Array.from({ length: count }, (_, i) => ({ x: left + (i % columns) * w * (1 + gap), y: top + Math.floor(i / columns) * h * (1 + gap * 1.4), width: w, height: h }));
}
