/** What this browser can draw with, and which backend and profile to start with. */
import type { Backend } from "../scene/types";
import type { ProfileId } from "./quality";

export interface Capabilities {
  webgl2: boolean;
  canvas2d: boolean;
  /** The graphics driver's name, where the browser tells. Never leaves the device. */
  renderer: string | null;
  /** WebGL is drawn by the processor: correct, but slow. */
  software: boolean;
  maxTexture: number;
  /** The graphics card draws (WebGL 2, or else WebGL 1, isn't drawn by the processor). Unknown counts as yes. */
  accelerated?: boolean;
  halfFloat: boolean;
  /** https or localhost: keeping the screen awake needs it. */
  secure: boolean;
  cores: number;
  touch: boolean;
}

const SOFTWARE = /swiftshader|llvmpipe|softpipe|software|basic render/i;

export function isSoftware(renderer: string | null): boolean {
  return renderer !== null && SOFTWARE.test(renderer);
}

export function rendererOf(gl: WebGL2RenderingContext): string | null {
  const info = gl.getExtension("WEBGL_debug_renderer_info");
  const name: unknown = gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER);
  return typeof name === "string" ? name : null;
}

let known: Capabilities | null = null;

/** Asks once; the test context is given back at once (a page may only have a few). */
export function capabilities(createCanvas: () => HTMLCanvasElement = () => document.createElement("canvas")): Capabilities {
  if (known) return known;
  const found: Capabilities = {
    webgl2: false,
    canvas2d: false,
    renderer: null,
    software: false,
    maxTexture: 0,
    halfFloat: false,
    secure: typeof isSecureContext === "boolean" && isSecureContext,
    cores: typeof navigator === "undefined" ? 2 : navigator.hardwareConcurrency || 2,
    touch: typeof navigator !== "undefined" && navigator.maxTouchPoints > 0,
  };
  try {
    found.canvas2d = Boolean(createCanvas().getContext("2d"));
    const gl = createCanvas().getContext("webgl2");
    if (gl) {
      found.webgl2 = true;
      found.renderer = rendererOf(gl);
      found.software = isSoftware(found.renderer);
      found.maxTexture = gl.getParameter(gl.MAX_TEXTURE_SIZE) as number;
      found.halfFloat = Boolean(gl.getExtension("EXT_color_buffer_float") || gl.getExtension("EXT_color_buffer_half_float"));
      gl.getExtension("WEBGL_lose_context")?.loseContext();
    }
    found.accelerated = found.webgl2 ? !found.software : acceleratedOld(createCanvas());
  } catch {
    // Blocked or broken: what is false stays false.
  }
  known = found;
  return found;
}

/** Without WebGL 2: whether old WebGL works on the graphics card. Where it doesn't, canvases are drawn by the processor too. */
function acceleratedOld(canvas: HTMLCanvasElement): boolean {
  const gl = canvas.getContext("webgl");
  if (!gl) return false;
  const info = gl.getExtension("WEBGL_debug_renderer_info");
  const name: unknown = gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER);
  gl.getExtension("WEBGL_lose_context")?.loseContext();
  return !isSoftware(typeof name === "string" ? name : null);
}

export function forgetCapabilities(): void {
  known = null;
}

/** The backends to try, best first. `preferred` = the person's choice for this device. */
export function backendOrder(caps: Pick<Capabilities, "webgl2" | "canvas2d">, preferred: Backend | "auto" = "auto"): Backend[] {
  const all: Backend[] = [];
  if (caps.webgl2) all.push("webgl2");
  if (caps.canvas2d) all.push("canvas2d");
  all.push("lite");
  if (preferred === "auto" || !all.includes(preferred)) return all;
  return [preferred, ...all.slice(all.indexOf(preferred) + 1)];
}

export type LiteReason = "battery" | "slow";

/**
 * Why "auto" draws the lightweight picture, or null: Battery saver, or a browser that draws everything with the
 * processor (a canvas there costs more than the music is worth). A backend the person chose is always tried.
 */
export function liteReason(caps: Pick<Capabilities, "accelerated" | "webgl2" | "canvas2d">, preferred: Backend | "auto", battery: boolean): LiteReason | null {
  if (preferred !== "auto") return null;
  if (battery) return "battery";
  return caps.accelerated === false || (!caps.webgl2 && !caps.canvas2d) ? "slow" : null;
}

export const LITE_REASONS: Record<LiteReason, string> = {
  battery: "Battery saver shows the lightweight picture.",
  slow: "This browser draws without the graphics card, so the lightweight picture runs. Another way of drawing can be chosen in the settings.",
};

/** A profile to start with; the scaler corrects it by measured frame times, so this only needs to be roughly right. */
export function suggestedProfile(caps: Capabilities): ProfileId {
  if (!caps.webgl2 || caps.software) return "low";
  if (caps.touch && caps.cores <= 6) return "low";
  return "balanced";
}
