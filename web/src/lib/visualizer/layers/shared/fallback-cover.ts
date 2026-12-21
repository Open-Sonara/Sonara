/**
 * A cover for songs that have none: large, calm shapes in the picture's colors. The same song always gets the same one.
 * It says nothing that isn't true: no title, no letters, only a picture.
 */

const SIZE = 768;

function hash(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i += 1) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return h >>> 0;
}

/** Even numbers 0–1 from a start value. */
export function dice(start: number): () => number {
  let a = start >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

type Ctx = CanvasRenderingContext2D;
type Dice = () => number;

/** `color` ("rgb(…)") with an opacity. */
const clear = (color: string, alpha: number) => color.replace("rgb(", "rgba(").replace(")", `,${alpha})`);

function ground(ctx: Ctx, roll: Dice, colors: string[], dark: string): void {
  ctx.fillStyle = dark;
  ctx.fillRect(0, 0, SIZE, SIZE);
  const turn = roll() * Math.PI * 2;
  const x = Math.cos(turn) * SIZE * 0.6;
  const y = Math.sin(turn) * SIZE * 0.6;
  const fill = ctx.createLinearGradient(SIZE / 2 - x, SIZE / 2 - y, SIZE / 2 + x, SIZE / 2 + y);
  fill.addColorStop(0, clear(colors[0], 0.85));
  fill.addColorStop(1, clear(colors[1 % colors.length], 0.25));
  ctx.fillStyle = fill;
  ctx.fillRect(0, 0, SIZE, SIZE);
}

/** A few large discs, lit from one side, one behind the other. */
function discs(ctx: Ctx, roll: Dice, colors: string[], dark: string): void {
  const turn = roll() * Math.PI * 2;
  for (let i = 0; i < 4; i += 1) {
    const r = SIZE * (0.46 - i * 0.085 + roll() * 0.05);
    const away = SIZE * (0.1 + i * 0.075);
    const x = SIZE / 2 + Math.cos(turn + i * 1.9) * away;
    const y = SIZE / 2 + Math.sin(turn + i * 1.9) * away;
    const color = colors[(i + 1) % colors.length];
    const fill = ctx.createLinearGradient(x - r * 0.7, y - r * 0.7, x + r * 0.7, y + r * 0.7);
    fill.addColorStop(0, color);
    fill.addColorStop(1, clear(color, 0.12));
    ctx.shadowColor = clear(dark, 0.55);
    ctx.shadowBlur = SIZE * 0.08;
    ctx.shadowOffsetY = SIZE * 0.02;
    ctx.fillStyle = fill;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.shadowColor = "transparent";
  ctx.shadowOffsetY = 0;
}

/** Bands around one corner, like a rainbow. */
function arches(ctx: Ctx, roll: Dice, colors: string[], dark: string): void {
  const corner = Math.floor(roll() * 4);
  const x = corner % 2 ? SIZE * 0.92 : SIZE * 0.08;
  const y = corner > 1 ? SIZE * 0.92 : SIZE * 0.08;
  const rings = 5 + Math.floor(roll() * 3);
  const step = (SIZE * 1.02) / rings;
  for (let i = rings; i > 0; i -= 1) {
    ctx.fillStyle = i % 2 ? colors[Math.floor(i / 2) % colors.length] : clear(dark, 0.72);
    ctx.beginPath();
    ctx.arc(x, y, step * (i - 0.28), 0, Math.PI * 2);
    ctx.fill();
  }
}

/** Hills, one behind the other. */
function waves(ctx: Ctx, roll: Dice, colors: string[], dark: string): void {
  const lamp = { x: SIZE * (0.25 + roll() * 0.5), y: SIZE * (0.24 + roll() * 0.14), r: SIZE * (0.1 + roll() * 0.08) };
  ctx.fillStyle = colors[2 % colors.length];
  ctx.beginPath();
  ctx.arc(lamp.x, lamp.y, lamp.r, 0, Math.PI * 2);
  ctx.fill();
  const rows = 6;
  for (let i = 0; i < rows; i += 1) {
    const top = SIZE * (0.4 + i * 0.1);
    const a = 1.2 + roll() * 1.6;
    const b = roll() * 7;
    const fill = ctx.createLinearGradient(0, top - SIZE * 0.08, 0, top + SIZE * 0.3);
    fill.addColorStop(0, colors[(i + 1) % colors.length]);
    fill.addColorStop(1, dark);
    ctx.fillStyle = fill;
    ctx.beginPath();
    ctx.moveTo(0, SIZE);
    for (let k = 0; k <= 48; k += 1) {
      const u = k / 48;
      ctx.lineTo(u * SIZE, top + SIZE * 0.055 * Math.sin(u * Math.PI * a + b) + SIZE * 0.018 * Math.sin(u * Math.PI * a * 2.7 + b * 2));
    }
    ctx.lineTo(SIZE, SIZE);
    ctx.fill();
  }
}

/** A board of quarter circles and discs. */
function tiles(ctx: Ctx, roll: Dice, colors: string[], dark: string): void {
  const n = 4;
  const s = SIZE / n;
  for (let row = 0; row < n; row += 1)
    for (let column = 0; column < n; column += 1) {
      const x = column * s;
      const y = row * s;
      const back = Math.floor(roll() * (colors.length + 2));
      ctx.fillStyle = back < colors.length ? clear(colors[back], 0.5) : dark;
      ctx.fillRect(x, y, s + 1, s + 1);
      ctx.fillStyle = colors[(back + 1 + Math.floor(roll() * (colors.length - 1))) % colors.length];
      const kind = roll();
      ctx.beginPath();
      if (kind < 0.62) {
        const cx = x + (roll() < 0.5 ? 0 : s);
        const cy = y + (roll() < 0.5 ? 0 : s);
        ctx.save();
        ctx.rect(x, y, s + 1, s + 1);
        ctx.clip();
        ctx.beginPath();
        ctx.arc(cx, cy, s, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      } else if (kind < 0.86) {
        ctx.arc(x + s / 2, y + s / 2, s * 0.3, 0, Math.PI * 2);
        ctx.fill();
      }
    }
}

const MOTIFS = [discs, arches, waves, tiles];

export function drawFallback(text: string, colors: string[], dark: string): HTMLCanvasElement {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = SIZE;
  const ctx = canvas.getContext("2d");
  if (!ctx) return canvas;
  const roll = dice(hash(text));
  const motif = MOTIFS[Math.floor(roll() * MOTIFS.length)];
  ground(ctx, roll, colors, dark);
  motif(ctx, roll, colors, dark);
  // Paper: a trace of grain, and darker towards the lower edge.
  const shade = ctx.createLinearGradient(0, 0, 0, SIZE);
  shade.addColorStop(0, "rgba(255,255,255,0.05)");
  shade.addColorStop(1, "rgba(0,0,0,0.22)");
  ctx.fillStyle = shade;
  ctx.fillRect(0, 0, SIZE, SIZE);
  for (let i = 0; i < 9000; i += 1) {
    ctx.fillStyle = i % 2 ? "rgba(255,255,255,0.045)" : "rgba(0,0,0,0.05)";
    ctx.fillRect(Math.floor(roll() * SIZE), Math.floor(roll() * SIZE), 2, 2);
  }
  return canvas;
}
