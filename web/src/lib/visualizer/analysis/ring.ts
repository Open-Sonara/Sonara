/** The last frames with their times: for sources that can't be delayed at their origin (another device). */
import { copyFrame, createFrame, sizeFrame, type AnalysisFrame } from "./frame";

export class FrameRing {
  private readonly frames: AnalysisFrame[];
  private readonly times: Float64Array;
  private next = 0;
  private count = 0;

  constructor(
    private readonly size: number,
    fftSize: number,
    stereo: boolean,
  ) {
    this.frames = Array.from({ length: size }, () => createFrame(fftSize, stereo));
    this.times = new Float64Array(size);
  }

  clear(): void {
    this.count = 0;
  }

  push(frame: AnalysisFrame, now: number): void {
    const slot = this.frames[this.next];
    if (slot.bins !== frame.bins || (slot.spectrumL !== slot.spectrum) !== frame.hasStereo) sizeFrame(slot, frame.bins * 2, frame.spectrumL !== frame.spectrum);
    copyFrame(frame, slot);
    this.times[this.next] = now;
    this.next = (this.next + 1) % this.size;
    this.count = Math.min(this.size, this.count + 1);
  }

  /** The newest frame that is at least `delayMs` old, or null while there is none. */
  at(now: number, delayMs: number): AnalysisFrame | null {
    for (let k = 1; k <= this.count; k += 1) {
      const i = (this.next - k + this.size) % this.size;
      if (now - this.times[i] >= delayMs) return this.frames[i];
    }
    return null;
  }
}
