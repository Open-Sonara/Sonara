/**
 * A piece of text as a picture: set once (type.ts), drawn once in white on a canvas, then only moved, colored and
 * filled. The painter (painter.ts) makes a texture of it, or keeps colored copies for Canvas 2D.
 */
import type { GlScope } from "../../render/gl/scope";
import type { GlTexture } from "../../render/gl/targets";
import { piecesOf, setText, type Piece, type Setting } from "./type";

export interface TextLook {
  /** A real font family list. */
  family: string;
  weight: number;
  /** Pixels. */
  size: number;
  italic?: boolean;
  /** Share of the size between letters. */
  spacing?: number;
  /** Of the size, from row to row. */
  leading?: number;
  align?: -1 | 0 | 1;
}

const FAMILIES: Record<string, string> = {
  sans: "ui-sans-serif, system-ui, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif",
  serif: "ui-serif, 'Iowan Old Style', 'Palatino Linotype', Palatino, Georgia, Cambria, serif",
  rounded: "ui-rounded, 'SF Pro Rounded', 'Hiragino Maru Gothic ProN', Quicksand, Nunito, system-ui, sans-serif",
  mono: "ui-monospace, SFMono-Regular, Menlo, Consolas, 'Liberation Mono', monospace",
};

/** The family of a font choice (scene/words.ts). */
export function familyOf(font: string, fonts: { display: string; body: string }): string {
  return FAMILIES[font] ?? (font === "body" ? fonts.body : fonts.display);
}

let ruler: CanvasRenderingContext2D | null = null;
function rulerFor(look: TextLook): CanvasRenderingContext2D {
  ruler ??= document.createElement("canvas").getContext("2d");
  if (!ruler) throw new Error("This browser gives no 2D canvas.");
  dress(ruler, look);
  return ruler;
}

function dress(ctx: CanvasRenderingContext2D, look: TextLook): void {
  ctx.font = `${look.italic ? "italic " : ""}${look.weight} ${look.size.toFixed(2)}px ${look.family}`;
  ctx.textBaseline = "alphabetic";
  ctx.textAlign = "left";
  // Not in every browser; the text is then set without it, in measuring and drawing alike.
  if ("letterSpacing" in ctx) ctx.letterSpacing = `${((look.spacing ?? 0) * look.size).toFixed(2)}px`;
}

/** How wide a text is in one row, and the rows it breaks into. */
export function widthOf(text: string, look: TextLook): number {
  return rulerFor(look).measureText(text).width;
}
export function rowsOf(text: string, look: TextLook, maxWidth: number): string[] {
  const ctx = rulerFor(look);
  const { rows, tokens } = setText(text, maxWidth, 99, (part) => ctx.measureText(part).width);
  return rows.map((_, r) =>
    tokens
      .filter((t) => t.row === r)
      .sort((a, b) => a.from - b.from)
      .map((t) => t.text)
      .join("")
      .trimEnd(),
  );
}

/** Room around the letters, of the size: for swashes, shadows and soft edges. */
const PAD = 0.45;

export class Words {
  readonly setting: Setting;
  /** Of the text itself. */
  readonly width: number;
  readonly height: number;
  /** Around it on every side of the picture. */
  readonly pad: number;
  readonly rowHeight: number;
  /** For the painter. */
  texture: GlTexture | null = null;
  readonly copies: { color: number; shadow: number; canvas: HTMLCanvasElement }[] = [];
  private readonly rise: number;

  constructor(
    readonly text: string,
    readonly look: TextLook,
    maxWidth: number,
    maxRows: number,
    /** Character ranges that light up one after another. */
    ranges: readonly { from: number; to: number }[] = [],
  ) {
    const ctx = rulerFor(look);
    const measure = (part: string) => ctx.measureText(part).width;
    this.setting = setText(text, maxWidth, Math.max(1, maxRows), measure);
    this.pieces = ranges.length ? piecesOf(this.setting, ranges, measure) : [];
    this.pad = Math.ceil(look.size * PAD);
    this.rowHeight = look.size * (look.leading ?? 1.18);
    this.width = Math.max(1, this.setting.width);
    this.height = Math.max(1, this.setting.rows.length * this.rowHeight);
    // Capitals and digits sit in the middle of the row, whatever the font says about its own height.
    this.rise = (this.rowHeight + look.size * 0.7) / 2;
  }

  readonly pieces: Piece[][];

  get empty(): boolean {
    return this.setting.tokens.length === 0;
  }

  /** The row's left edge within the text. */
  rowX(row: number): number {
    return ((this.width - this.setting.rows[row].width) * ((this.look.align ?? 0) + 1)) / 2;
  }

  /** Pixels of the whole picture, with the room around the text. */
  get pictureWidth(): number {
    return Math.ceil(this.width) + this.pad * 2;
  }
  get pictureHeight(): number {
    return Math.ceil(this.height) + this.pad * 2;
  }

  /** Draws the text with its top left corner (of the picture) at 0, 0. */
  draw(ctx: CanvasRenderingContext2D, color: string): void {
    dress(ctx, this.look);
    ctx.fillStyle = color;
    for (const t of this.setting.tokens) {
      ctx.direction = t.rtl ? "rtl" : "ltr";
      // With "left", the text starts at its left edge in both directions.
      ctx.fillText(t.text.trimEnd(), this.pad + this.rowX(t.row) + t.x, this.pad + t.row * this.rowHeight + this.rise);
    }
    ctx.direction = "ltr";
  }

  dispose(scope: GlScope | null): void {
    if (scope) scope.free(this.texture);
    this.texture = null;
    for (const { canvas } of this.copies.splice(0)) canvas.width = canvas.height = 0;
  }
}
