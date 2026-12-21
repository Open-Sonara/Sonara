/**
 * When a preset takes its next step. MilkDrop's pictures live from step to step (what fades by 2 % does so each time),
 * and presets were made at 30 to 60 steps a second. So there is one step per frame, except on faster screens and at
 * another speed: then steps come at their own pace.
 */
const MOST_PER_SECOND = 60;
const LEAST_PER_SECOND = 20;
/** More than this at once would only make a slow device slower. */
const MOST_AT_ONCE = 3;

export class StepClock {
  /** Steps per second, as presets hear it (`fps`). */
  rate = MOST_PER_SECOND;
  /** 0–1: how far the time is between the last step and the next. */
  between = 1;
  /** Steps come so much slower than frames that the pictures between two are worth showing. */
  slow = false;
  private due = 0;
  private average = 0;

  /** How many steps this frame takes. `dt`: visual seconds, 0 while everything stands still. */
  tick(dt: number, speed: number): number {
    if (!(dt > 0) || speed <= 0) return 0;
    this.average = this.average === 0 ? dt : this.average + (dt - this.average) * 0.05;
    const wanted = Math.max(LEAST_PER_SECOND, Math.min(MOST_PER_SECOND, 1 / this.average));
    // The number stays the same as long as nothing really changes: some presets calculate with it.
    if (Math.abs(wanted - this.rate) > this.rate * 0.12) this.rate = Math.round(wanted);
    const each = Math.min(dt, this.average * 2) * this.rate * speed;
    this.slow = this.average * this.rate * speed < 0.8;
    this.due += each;
    let steps = Math.floor(this.due);
    if (!this.slow) {
      // Frames never come exactly on time. Close to a whole step is one.
      const nearest = Math.round(this.due);
      if (Math.abs(this.due - nearest) < 0.35) steps = nearest;
    }
    this.due -= steps;
    if (steps > MOST_AT_ONCE) steps = MOST_AT_ONCE;
    this.between = this.slow ? Math.max(0, Math.min(1, this.due)) : 1;
    return steps;
  }
}
