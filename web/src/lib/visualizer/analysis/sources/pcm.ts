/** Analysis of samples that are at hand: the sample signal, a decoded file in the lab, test tones. */
import { Fft } from "../fft";
import type { Signal } from "../features";
import type { Basis } from "../frame";
import type { SignalSource, SourceId } from "./types";

export interface Pcm {
  sampleRate: number;
  /** Writes `count` samples from sample `from` on (which may be negative) into both arrays, starting at `at`. */
  render(from: number, count: number, left: Float32Array, right: Float32Array, at: number): void;
}

const ONSET_FFT = 1024;

export function createPcmSource(pcm: Pcm, basis: Basis, id: SourceId = "demo"): SignalSource {
  let end = Number.NaN;
  let fft: Fft | null = null;
  let short: Fft | null = null;
  let mono = new Float32Array(0);
  let offset = 0;
  return {
    id,
    kind: "signal",
    basis,
    sampleRate: pcm.sampleRate,
    state: () => ({ ready: true, reason: null }),
    open: () => undefined,
    close() {
      fft = short = null;
      end = Number.NaN;
    },
    onsetSize: (needs) => (needs.tempo && needs.fftSize > ONSET_FFT * 2 ? ONSET_FFT : null),
    setOffset(ms) {
      offset = ms / 1000;
    },
    delay: () => ({ ms: offset * 1000, clamped: false }),
    read(signal: Signal, position) {
      const size = signal.fftSize;
      if (fft?.size !== size) {
        fft = new Fft(size);
        mono = new Float32Array(size);
        end = Number.NaN;
      }
      const next = Math.floor((position - offset) * pcm.sampleRate);
      const fresh = next - end;
      if (fresh > 0 && fresh < size) {
        signal.timeL.copyWithin(0, fresh);
        if (signal.stereo) signal.timeR.copyWithin(0, fresh);
        pcm.render(end, fresh, signal.timeL, signal.stereo ? signal.timeR : mono, size - fresh);
      } else if (fresh !== 0) pcm.render(next - size, size, signal.timeL, signal.stereo ? signal.timeR : mono, 0);
      end = next;
      fft.decibels(signal.timeL, signal.dbL);
      if (signal.stereo) fft.decibels(signal.timeR, signal.dbR);
      if (signal.onsetDb) {
        short ??= new Fft(signal.onsetDb.length * 2);
        if (signal.stereo) for (let i = 0; i < size; i += 1) mono[i] = (signal.timeL[i] + signal.timeR[i]) / 2;
        else mono.set(signal.timeL);
        short.decibels(mono, signal.onsetDb);
      }
      return true;
    },
  };
}
