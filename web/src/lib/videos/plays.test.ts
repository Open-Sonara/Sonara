import { describe, expect, it, vi } from "vitest";
import { watchCounter } from "./plays";

/** Reports the position every quarter of a second from `from` to `to`. */
function play(counter: ReturnType<typeof watchCounter>, from: number, to: number, heard = true) {
  for (let t = from; t <= to; t += 0.25) counter.onTime(t, heard);
}

describe("watchCounter", () => {
  it("reports one play once the video was watched long enough", () => {
    const report = vi.fn();
    const counter = watchCounter(30_000, report);
    play(counter, 0, 29.75);
    expect(report).not.toHaveBeenCalled();
    play(counter, 30, 120);
    expect(report).toHaveBeenCalledTimes(1);
  });

  it("doesn’t count skipped parts", () => {
    const report = vi.fn();
    const counter = watchCounter(30_000, report);
    for (const start of [0, 60, 10, 200]) play(counter, start, start + 5);
    expect(report).not.toHaveBeenCalled();
    play(counter, 220, 231);
    expect(report).toHaveBeenCalledTimes(1);
  });

  it("counts only while the video is what’s heard, not while it lines up with the song", () => {
    const report = vi.fn();
    const counter = watchCounter(5_000, report);
    play(counter, 0, 20, false);
    play(counter, 20.25, 24);
    expect(report).not.toHaveBeenCalled();
    play(counter, 24.25, 26);
    expect(report).toHaveBeenCalledTimes(1);
  });

  it("reports nothing to a server that doesn’t count videos", () => {
    const report = vi.fn();
    play(watchCounter(undefined, report), 0, 300);
    expect(report).not.toHaveBeenCalled();
  });
});
