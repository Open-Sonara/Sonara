import type { EqChain } from "@/lib/api/types";
import { biquadParams, dbToGain, DEFAULT_SAMPLE_RATE } from "@/lib/player/eq";

/**
 * One equalizer stage of a deck's Web Audio chain (Phase 32): input → preamp → filters → output. Changes of
 * frequency, gain, Q or preamp glide (`setTargetAtTime`); adding, removing or retyping bands builds a second chain
 * and crossfades to it, so nothing clicks while music plays. Shared with Sonara Desktop: no `next/*` imports.
 */

/** Seconds: parameter changes settle within about 50 ms. */
export const GLIDE_S = 0.015;
/** Seconds: the crossfade between two filter chains. */
export const SWAP_S = 0.04;

interface Branch {
  pre: GainNode;
  filters: BiquadFilterNode[];
  out: GainNode;
  /** The band types in order: the same key means the filters can be changed in place. */
  key: string;
}

let sampleRate = DEFAULT_SAMPLE_RATE;

/** The engine's sample rate, for drawing curves exactly as they play. */
export function engineSampleRate(): number {
  return sampleRate;
}

export function setEngineSampleRate(rate: number): void {
  if (Number.isFinite(rate) && rate > 0) sampleRate = rate;
}

function setParam(ctx: BaseAudioContext, param: AudioParam, value: number, smooth: boolean): void {
  if (smooth) {
    param.setTargetAtTime(value, ctx.currentTime, GLIDE_S);
  } else {
    param.cancelScheduledValues(0);
    param.value = value;
  }
}

export class EqStage {
  readonly input: GainNode;
  readonly output: GainNode;
  private branch: Branch;
  private retiring = new Set<{ branch: Branch; timer: ReturnType<typeof setTimeout> }>();

  constructor(private readonly ctx: BaseAudioContext) {
    this.input = ctx.createGain();
    this.output = ctx.createGain();
    this.branch = this.build({ bands: [], preamp_db: 0 }, 1);
  }

  /** Plays this chain (null: pass the sound through unchanged). `smooth` glides and crossfades while music plays. */
  setChain(chain: EqChain | null, smooth = true): void {
    const bands = (chain?.bands ?? []).filter((b) => b.enabled);
    const key = bands.map((b) => b.type).join(",");
    const live = smooth && (this.ctx as AudioContext).state === "running";
    if (key === this.branch.key) {
      setParam(this.ctx, this.branch.pre.gain, dbToGain(chain?.preamp_db ?? 0), live);
      bands.forEach((band, i) => {
        const f = this.branch.filters[i];
        const p = biquadParams(band, this.ctx.sampleRate);
        setParam(this.ctx, f.frequency, p.frequency, live);
        setParam(this.ctx, f.Q, p.Q, live);
        setParam(this.ctx, f.gain, p.gain, live);
      });
      return;
    }
    const old = this.branch;
    const next = this.build({ bands, preamp_db: chain?.preamp_db ?? 0 }, live ? 0 : 1);
    this.branch = next;
    if (!live) {
      this.drop(old);
      return;
    }
    const t = this.ctx.currentTime;
    for (const [param, target] of [[old.out.gain, 0], [next.out.gain, 1]] as const) {
      param.cancelScheduledValues(t);
      param.setValueAtTime(param.value, t);
      param.linearRampToValueAtTime(target, t + SWAP_S);
    }
    const entry = { branch: old, timer: setTimeout(() => {
      this.retiring.delete(entry);
      this.drop(old);
    }, SWAP_S * 3000) };
    this.retiring.add(entry);
  }

  /** Disconnects everything (the engine is going away). */
  dispose(): void {
    for (const { branch, timer } of this.retiring) {
      clearTimeout(timer);
      this.drop(branch);
    }
    this.retiring.clear();
    this.drop(this.branch);
    this.input.disconnect();
    this.output.disconnect();
  }

  /** The number of filters playing now (for tests and the engine's state). */
  get filterCount(): number {
    return this.branch.filters.length;
  }

  private build(chain: EqChain, level: number): Branch {
    const pre = this.ctx.createGain();
    pre.gain.value = dbToGain(chain.preamp_db);
    const filters = chain.bands.map((band) => {
      const f = this.ctx.createBiquadFilter();
      const p = biquadParams(band, this.ctx.sampleRate);
      f.type = p.type;
      f.frequency.value = p.frequency;
      f.Q.value = p.Q;
      f.gain.value = p.gain;
      return f;
    });
    const out = this.ctx.createGain();
    out.gain.value = level;
    let last: AudioNode = pre;
    for (const f of filters) {
      last.connect(f);
      last = f;
    }
    last.connect(out);
    this.input.connect(pre);
    out.connect(this.output);
    return { pre, filters, out, key: chain.bands.map((b) => b.type).join(",") };
  }

  private drop(branch: Branch): void {
    try {
      this.input.disconnect(branch.pre);
    } catch {
      // already disconnected
    }
    branch.pre.disconnect();
    for (const f of branch.filters) f.disconnect();
    branch.out.disconnect();
  }
}
