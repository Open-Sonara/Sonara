/** A jump larger than this between two time reports is a seek, not watching (players report several times a second). */
const LONGEST_STEP_S = 3;

/**
 * Counts one play of a video once it was really watched for `countsAfterMs` (Phase 43): `onTime` takes the position each
 * time the player reports it, `report` runs once. Without `countsAfterMs` (an older server) nothing is reported.
 */
export function watchCounter(countsAfterMs: number | undefined, report: () => void): { onTime: (seconds: number, heard: boolean) => void } {
  let last: number | null = null;
  let watched = 0;
  let done = countsAfterMs === undefined;
  return {
    onTime(seconds, heard) {
      const step = last === null ? 0 : seconds - last;
      last = seconds;
      if (done || !heard || step <= 0 || step > LONGEST_STEP_S) return;
      watched += step;
      if (watched * 1000 < (countsAfterMs ?? 0)) return;
      done = true;
      report();
    },
  };
}
