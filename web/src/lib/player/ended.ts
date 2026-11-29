/**
 * Whether an "ended" event means the browser couldn't decode the track rather than that it finished: a long track
 * that "ends" without ever getting past its first second. `reached` is the furthest position seen while it played;
 * it matters because Chrome reports `currentTime` 0 when an Ogg/Opus file ends, which made finished transcodes look
 * broken (they were reloaded and played again from the start).
 */
export function endedWithoutPlaying(duration: number, currentTime: number, reached: number, partOfFile: boolean): boolean {
  return !partOfFile && Number.isFinite(duration) && duration >= 5 && Math.max(currentTime, reached) < 1;
}
