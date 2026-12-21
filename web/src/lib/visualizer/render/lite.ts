/**
 * The lightweight picture: no canvas, no shader. A soft gradient of the preset's colors that drifts slowly, the cover,
 * the title and up to 24 bars that only change their CSS transform. For Battery saver, for browsers that draw without
 * a graphics card, and as the safe place a preset that hangs is replaced by.
 */
import { MAX_HZ, MIN_HZ } from "../analysis/frame";
import { bandLevel } from "../analysis/features";
import { toCss } from "../scene/color";
import type { Compositor, Drawing, FrameInput } from "./compositor";
import type { StageMedia } from "./types";

export const LITE_BARS = 24;
/** The text and the bars don't need every frame of a fast screen. */
const EVERY_S = 1 / 32;
/** One turn of the gradient. */
const TURN_S = 140;

function element(tag: string, style: Partial<CSSStyleDeclaration>, parent?: HTMLElement): HTMLElement {
  const el = document.createElement(tag);
  Object.assign(el.style, style);
  parent?.append(el);
  return el;
}

/** Where bar `i` of `count` reads the spectrum, in Hz: by octave, like the other spectrums. */
export function liteBand(i: number, count = LITE_BARS): [number, number] {
  const ratio = MAX_HZ / 2 / MIN_HZ;
  return [MIN_HZ * ratio ** (i / count), MIN_HZ * ratio ** ((i + 1) / count)];
}

/** A bar's next height: up at once, down slowly (bars this large mustn't flicker). */
export function liteFall(level: number, goal: number, dt: number): number {
  return Math.max(goal, level - dt * 1.4);
}

export class LiteCompositor implements Compositor {
  readonly backend = "lite";
  readonly gl = null;
  readonly gpuMs = null;
  readonly canvas: HTMLElement;
  private readonly glow: HTMLElement;
  private readonly body: HTMLElement;
  private readonly cover: HTMLImageElement;
  private readonly side: HTMLElement;
  private readonly title: HTMLElement;
  private readonly artist: HTMLElement;
  private readonly row: HTMLElement;
  private readonly bars: HTMLElement[] = [];
  private readonly levels = new Float32Array(LITE_BARS);
  private readonly rgba = new Float32Array(4);
  private paletteVersion = -1;
  private brightness = -1;
  private transparent: boolean | null = null;
  private wide: boolean | null = null;
  private waited = Infinity;
  private turn = 0;
  private swell = 0;
  private shown: StageMedia | null = null;

  constructor() {
    this.canvas = element("div", { overflow: "hidden", contain: "strict", alignItems: "center", justifyContent: "center" });
    this.glow = element("div", { position: "absolute", inset: "-35%", willChange: "transform", pointerEvents: "none" }, this.canvas);
    this.body = element("div", { position: "relative", display: "flex", alignItems: "center", justifyContent: "center", width: "100%", height: "100%", boxSizing: "border-box" }, this.canvas);
    this.cover = element("img", { aspectRatio: "1", objectFit: "cover", borderRadius: "3%", display: "none", flex: "none", boxShadow: "0 1.2vmin 5vmin rgba(0,0,0,0.38)" }, this.body) as HTMLImageElement;
    this.cover.alt = "";
    this.cover.decoding = "async";
    this.side = element("div", { display: "flex", flexDirection: "column", minWidth: "0", gap: "2.5vmin" }, this.body);
    const words = element("div", { minWidth: "0", textShadow: "0 1px 0.6vmin rgba(0,0,0,0.35)" }, this.side);
    this.title = element("div", { fontWeight: "650", lineHeight: "1.2", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }, words);
    this.artist = element("div", { opacity: "0.78", lineHeight: "1.3", marginTop: "0.6vmin", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }, words);
    this.row = element("div", { display: "flex", alignItems: "flex-end", gap: "0.7%" }, this.side);
    for (let i = 0; i < LITE_BARS; i += 1) this.bars.push(element("div", { flex: "1", height: "100%", borderRadius: "999px", transformOrigin: "bottom", transform: "scaleY(0.03)", willChange: "transform" }, this.row));
  }

  /** Side by side on wide screens, one above the other on tall ones. */
  resize(width: number, height: number): void {
    const wide = width >= height * 1.2;
    if (wide === this.wide) return;
    this.wide = wide;
    Object.assign(this.body.style, wide ? { flexDirection: "row", gap: "5vmin", padding: "8vmin 9vmin" } : { flexDirection: "column", gap: "4.5vmin", padding: "10vmin 8vmin" });
    Object.assign(this.cover.style, wide ? { height: "min(60vmin, 44vw)", width: "auto" } : { width: "min(68vw, 42vh)", height: "auto" });
    Object.assign(this.side.style, wide ? { flex: "0 1 min(46vw, 76vmin)", width: "auto" } : { flex: "none", width: "min(84vw, 60vh)" });
    this.align();
    this.title.style.fontSize = wide ? "clamp(1.1rem, 4.4vmin, 3rem)" : "clamp(1.05rem, 5.4vmin, 2.6rem)";
    this.artist.style.fontSize = wide ? "clamp(0.9rem, 3vmin, 2rem)" : "clamp(0.85rem, 3.8vmin, 1.8rem)";
    this.row.style.height = wide ? "14vmin" : "11vmin";
  }
  /** Text beside a cover starts at its edge; otherwise it stands in the middle. */
  private align(): void {
    this.side.style.textAlign = this.wide && this.cover.style.display !== "none" ? "left" : "center";
  }
  reset(): void {
    this.waited = Infinity;
    this.paletteVersion = -1;
  }
  prepare(): Promise<void> {
    return Promise.resolve();
  }

  draw(drawing: Drawing, input: FrameInput): void {
    this.waited += input.dt;
    if (this.waited < EVERY_S) return;
    const dt = Math.min(0.1, this.waited);
    this.waited = 0;
    if (this.wide === null) this.resize(16, 9);
    const run = drawing.next ?? drawing.current;
    const { palette } = run;
    const { track, artworkUrl, fonts } = input.media;
    if (input.media !== this.shown) {
      this.shown = input.media;
      this.title.textContent = track?.title ?? "";
      this.artist.textContent = track?.artist ?? "";
      this.title.style.fontFamily = fonts.display;
      this.artist.style.fontFamily = fonts.body;
      this.cover.style.display = artworkUrl ? "block" : "none";
      if (artworkUrl) {
        if (this.cover.getAttribute("src") !== artworkUrl) this.cover.src = artworkUrl;
      } else this.cover.removeAttribute("src");
      this.align();
    }
    if (this.paletteVersion !== palette.version || this.brightness !== input.safety.brightness || this.transparent !== input.transparent) {
      this.paletteVersion = palette.version;
      this.brightness = input.safety.brightness;
      this.transparent = input.transparent;
      this.canvas.style.background = input.transparent ? "transparent" : toCss(palette.background);
      this.canvas.style.color = toCss(palette.text);
      this.canvas.style.filter = input.safety.brightness < 1 ? `brightness(${input.safety.brightness})` : "";
      const a = toCss(palette.ramp(0, this.rgba), 0.42);
      const b = toCss(palette.ramp(0.5, this.rgba), 0.3);
      const c = toCss(palette.ramp(1, this.rgba), 0.34);
      this.glow.style.display = input.transparent ? "none" : "block";
      this.glow.style.background = `radial-gradient(circle at 34% 38%, ${a}, transparent 34%), radial-gradient(circle at 68% 62%, ${c}, transparent 36%), radial-gradient(circle at 52% 30%, ${b}, transparent 42%)`;
      this.bars.forEach((bar, i) => (bar.style.background = toCss(palette.ramp(i / (LITE_BARS - 1), this.rgba), 0.92)));
    }
    const { frame } = input;
    // The colors drift whether music plays or not: a picture that stands still looks broken.
    this.turn = (this.turn + dt / TURN_S) % 1;
    this.swell += ((frame.basis === "none" ? 0 : frame.energy) - this.swell) * (1 - Math.exp(-dt / 0.8));
    const angle = this.turn * 360;
    this.glow.style.transform = `rotate(${angle.toFixed(2)}deg) scale(${(1 + 0.08 * this.swell + 0.03 * Math.sin(this.turn * Math.PI * 6)).toFixed(4)})`;
    for (let i = 0; i < LITE_BARS; i += 1) {
      const [from, to] = liteBand(i);
      const next = liteFall(this.levels[i], frame.basis === "none" ? 0 : bandLevel(frame, from, to), dt);
      if (Math.abs(next - this.levels[i]) < 0.004) continue;
      this.levels[i] = next;
      this.bars[i].style.transform = `scaleY(${Math.max(0.03, next).toFixed(3)})`;
    }
  }

  read(): null {
    return null;
  }

  dispose(): void {
    this.cover.removeAttribute("src");
    this.canvas.replaceChildren();
  }
}
