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
  } catch {
    // Blocked or broken: what is false stays false.
  }
  known = found;
  return found;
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

/** A profile to start with; the scaler corrects it by measured frame times, so this only needs to be roughly right. */
export function suggestedProfile(caps: Capabilities): ProfileId {
  if (!caps.webgl2 || caps.software) return "low";
  if (caps.touch && caps.cores <= 6) return "low";
  return "balanced";
}
