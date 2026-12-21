/**
 * The lightweight picture: no canvas, no shader. The preset's colors, the cover, the title and up to 24 bars that only
 * change their CSS transform. For browsers without a working canvas, for the battery, and as the safe place a preset
 * that hangs is replaced by.
 */
import { MAX_HZ, MIN_HZ } from "../analysis/frame";
import { bandLevel } from "../analysis/features";
import { toCss } from "../scene/color";
import type { Compositor, Drawing, FrameInput } from "./compositor";
import type { StageMedia } from "./types";

const BARS = 24;
/** The text and the bars don't need every frame of a fast screen. */
const EVERY_S = 1 / 32;

function element(tag: string, style: Partial<CSSStyleDeclaration>, parent?: HTMLElement): HTMLElement {
  const el = document.createElement(tag);
  Object.assign(el.style, style);
  parent?.append(el);
  return el;
}

export class LiteCompositor implements Compositor {
  readonly backend = "lite";
  readonly gl = null;
  readonly gpuMs = null;
  readonly canvas: HTMLElement;
  private readonly cover: HTMLImageElement;
  private readonly title: HTMLElement;
  private readonly artist: HTMLElement;
  private readonly bars: HTMLElement[] = [];
  private readonly levels = new Float32Array(BARS);
  private readonly rgba = new Float32Array(4);
  private paletteVersion = -1;
  private waited = Infinity;
  private shown: StageMedia | null = null;

  constructor() {
    this.canvas = element("div", { overflow: "hidden", display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: "4%", contain: "strict" });
    this.cover = element("img", { width: "min(38%, 38vh)", aspectRatio: "1", objectFit: "cover", borderRadius: "4%", display: "none" }, this.canvas) as HTMLImageElement;
    this.cover.alt = "";
    this.cover.decoding = "async";
    const words = element("div", { textAlign: "center", padding: "0 6%", maxWidth: "100%" }, this.canvas);
    this.title = element("div", { fontSize: "clamp(1rem, 2.4vmin, 2.2rem)", fontWeight: "600", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }, words);
    this.artist = element("div", { fontSize: "clamp(.85rem, 1.8vmin, 1.5rem)", opacity: "0.8", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }, words);
    const row = element("div", { display: "flex", alignItems: "flex-end", gap: "0.9%", width: "min(80%, 60rem)", height: "18%" }, this.canvas);
    for (let i = 0; i < BARS; i += 1) this.bars.push(element("div", { flex: "1", height: "100%", borderRadius: "999px", transformOrigin: "bottom", transform: "scaleY(0.02)", willChange: "transform" }, row));
  }

  resize(): void {
    // CSS does it.
  }
  reset(): void {
    this.waited = Infinity;
  }
  prepare(): Promise<void> {
    return Promise.resolve();
  }

  draw(drawing: Drawing, input: FrameInput): void {
    this.waited += input.dt;
    if (this.waited < EVERY_S) return;
    const dt = Math.min(0.1, this.waited);
    this.waited = 0;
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
    }
    if (this.paletteVersion !== palette.version) {
      this.paletteVersion = palette.version;
      this.canvas.style.background = input.transparent ? "transparent" : toCss(palette.background);
      this.canvas.style.color = toCss(palette.text);
      this.canvas.style.filter = input.safety.brightness < 1 ? `brightness(${input.safety.brightness})` : "";
      this.bars.forEach((bar, i) => (bar.style.background = toCss(palette.ramp(i / (BARS - 1), this.rgba))));
    }
    const ratio = MAX_HZ / 2 / MIN_HZ;
    for (let i = 0; i < BARS; i += 1) {
      const goal = bandLevel(input.frame, MIN_HZ * ratio ** (i / BARS), MIN_HZ * ratio ** ((i + 1) / BARS));
      // Falls slowly: bars this large mustn't flicker.
      const next = Math.max(goal, this.levels[i] - dt * 1.4);
      if (Math.abs(next - this.levels[i]) < 0.004) continue;
      this.levels[i] = next;
      this.bars[i].style.transform = `scaleY(${Math.max(0.02, next).toFixed(3)})`;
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
