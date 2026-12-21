/**
 * How heavy a shader is on this device, measured on small pictures before the first big one: reading the code can't tell
 * how long a graphics card takes, and one that is asked for too much at once stops answering for everybody.
 */
import { Refusal } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import type { RenderTarget } from "../../render/gl/targets";
import type { UpdateContext } from "../../render/types";
import { createFrame } from "../../analysis/frame";

/** Part of a frame's time that one shader may take. */
const SHARE = 0.55;
const STEPS = [1, 0.85, 0.7, 0.6, 0.5, 0.4, 0.33, 0.25] as const;
/** Longer than this for a frame at the lowest resolution, and it isn't shown. */
export const HOPELESS_MS = 150;
/** A first small picture that takes longer than this: compiling is allowed for, a hanging card isn't. */
const LONGEST_FIRST_MS = 6000;
const SIZES = [
  [64, 36],
  [256, 144],
  [640, 360],
] as const;

/** The part of the resolution that fits a frame. 0: not even the smallest does. */
export function scaleFor(msPerPixel: number, pixels: number, maxFps: number): number {
  const whole = msPerPixel * pixels;
  const budget = (SHARE * 1000) / maxFps;
  for (const scale of STEPS) if (whole * scale * scale <= budget) return scale;
  return whole * 0.25 * 0.25 > HOPELESS_MS ? 0 : 0.25;
}

/** A frame with music in it, so what the sound switches on is measured too. */
export function sampleContext(from: Pick<UpdateContext, "palette" | "quality" | "media" | "size">): UpdateContext {
  const frame = createFrame(2048);
  frame.hasSpectrum = frame.hasWaveform = frame.playing = true;
  frame.basis = "simulated";
  frame.spectrum.fill(0.5);
  frame.bands.fill(0.5);
  for (let i = 0; i < frame.waveform.length; i += 1) frame.waveform[i] = 0.5 * Math.sin(i / 20);
  Object.assign(frame, { bass: 0.7, mid: 0.6, treble: 0.5, energy: 0.7, beatPulse: 0.5, onsetPulse: 0.5, bpm: 120, position: 30, duration: 200 });
  return { ...from, frame, dt: 1 / 60, wall: 1 / 60, time: 5, beat: true, onset: true, camera: null as unknown as UpdateContext["camera"], pointer: { x: 0, y: 0, pressed: false, active: false }, motion: 1 };
}

const pause = (ms: number) => new Promise<void>((done) => setTimeout(done, ms));
/** What was measured before, by code and size of the loops: showing a preset again costs nothing. */
const known = new Map<string, number>();

/**
 * Milliseconds per pixel. `draw` draws everything once into a target of this scope; `ready` runs before it and isn't
 * measured. The measuring waits for the graphics card, so it only goes on to a bigger picture while the smaller one was
 * quick.
 */
export async function measure(scope: GlScope, key: string, ready: () => void, draw: (target: RenderTarget) => void): Promise<number> {
  const id = `${scope.caps.renderer}|${key}`;
  const before = known.get(id);
  if (before !== undefined) return before;
  const { gl, context } = scope;
  const pixel = new Uint8Array(4);
  const target = scope.target({ width: 32, height: 18, format: "rgba8" });
  const finish = () => {
    gl.bindFramebuffer(gl.FRAMEBUFFER, target.framebuffer);
    gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
  };
  const run = (work: (target: RenderTarget) => void) => {
    context.reset();
    ready();
    finish();
    const start = performance.now();
    work(target);
    finish();
    return performance.now() - start;
  };
  const clear = (to: RenderTarget) => scope.clear(to);

  context.reset();
  ready();
  draw(target);
  const fence = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0);
  gl.flush();
  const start = performance.now();
  if (fence) {
    for (;;) {
      const status = gl.clientWaitSync(fence, 0, 0);
      if (status !== gl.TIMEOUT_EXPIRED || context.lost || scope.disposed) break;
      if (performance.now() - start > LONGEST_FIRST_MS) throw new Refusal("it’s too slow for this device.");
      await pause(8);
    }
    gl.deleteSync(fence);
  }

  let perPixel = 0;
  // More than once: a card that was asleep needs a moment to wake up, and the first round makes room for passes.
  const round = (width: number, height: number) => Math.max(0, Math.min(run(draw), run(draw), run(draw)) - Math.min(run(clear), run(clear))) / (width * height);
  for (const [width, height] of SIZES) {
    if (scope.disposed || context.lost) return 0;
    scope.resize(target, width, height);
    perPixel = round(width, height);
    // Heavy? Once more a little later: the card may have been busy with something else (another tab, a closed scene),
    // and what is measured now stays for the whole visit.
    if (perPixel * 1280 * 720 > 4) {
      await pause(60);
      if (scope.disposed || context.lost) return 0;
      perPixel = Math.min(perPixel, round(width, height));
    }
    const next = SIZES[SIZES.findIndex((s) => s[0] === width) + 1];
    if (!next || perPixel * next[0] * next[1] > 6) break;
    // The picture that runs meanwhile gets its turn.
    await pause(0);
  }
  scope.free(target);
  if (known.size > 60) known.clear();
  known.set(id, perPixel);
  return perPixel;
}
