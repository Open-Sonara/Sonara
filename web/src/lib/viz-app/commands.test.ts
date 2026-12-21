import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { onVizCommand, parseVizCommand, runVizCommand, type VizCommandMessage } from "./commands";

const PRESET = "preset:0b9f7c1e-55aa-4c0e-8f5d-0123456789ab";
const message = (fields: Record<string, unknown>) => ({ type: "visualizer", id: "a".repeat(32), by: "flow", ...fields }) as VizCommandMessage;

describe("commands for this device", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("are read field by field", () => {
    expect(parseVizCommand(message({ action: "start" }))).toEqual({ action: "start", mode: "view" });
    expect(parseVizCommand(message({ action: "start", mode: "ambient", preset: "builtin:aurora", extra: 1 }))).toEqual({ action: "start", mode: "ambient", preset: "builtin:aurora" });
    expect(parseVizCommand(message({ action: "preset", preset: PRESET }))).toEqual({ action: "preset", preset: PRESET });
    expect(parseVizCommand(message({ action: "palette", source: "custom", colors: ["#ff8800", "url(x)"], behavior: "beat" }))).toEqual({
      action: "palette",
      source: "custom",
      colors: ["#ff8800"],
      behavior: "beat",
    });
    expect(parseVizCommand(message({ action: "palette", source: "artwork", colors: ["#ff8800"] }))).toEqual({ action: "palette", source: "artwork", behavior: "fixed" });
    expect(parseVizCommand(message({ action: "look", intensity: 0.4, brightness: 7 }))).toEqual({ action: "look", intensity: 0.4 });
    expect(parseVizCommand(message({ action: "quality", profile: "low" }))).toEqual({ action: "quality", profile: "low" });
    for (const action of ["stop", "next", "previous"]) expect(parseVizCommand(message({ action }))).toEqual({ action });
  });

  it("that don’t say something possible are none", () => {
    for (const fields of [
      { action: "start", mode: "wallpaper" },
      { action: "start", preset: "https://example.org/preset" },
      { action: "preset" },
      { action: "preset", preset: "builtin:<img>" },
      { action: "collection", collection: "all" },
      { action: "palette", source: "custom", colors: [] },
      { action: "palette", source: "elsewhere" },
      { action: "look" },
      { action: "look", brightness: Number.NaN },
      { action: "quality", profile: "extreme" },
      { action: "explode" },
      {},
    ])
      expect(parseVizCommand(message(fields)), JSON.stringify(fields)).toBeNull();
  });

  it("go to whoever shows the Visualizer, and its answer comes back", async () => {
    const obey = vi.fn().mockResolvedValue("needs_click");
    const stop = onVizCommand(obey);
    await expect(runVizCommand(message({ action: "start", mode: "immersive" }))).resolves.toBe("needs_click");
    expect(obey).toHaveBeenCalledExactlyOnceWith({ action: "start", mode: "immersive" });
    // the newest one takes them, and the older one leaving doesn’t take it away
    const newer = vi.fn().mockReturnValue("done");
    const stopNewer = onVizCommand(newer);
    stop();
    await expect(runVizCommand(message({ action: "next" }))).resolves.toBe("done");
    expect(obey).toHaveBeenCalledTimes(1);
    stopNewer();
  });

  it("wait a moment for a page that is just opening", async () => {
    const early = runVizCommand(message({ action: "start" }));
    await vi.advanceTimersByTimeAsync(800);
    const stop = onVizCommand(() => "done");
    await expect(early).resolves.toBe("done");
    stop();
    const nobody = runVizCommand(message({ action: "start" }));
    await vi.advanceTimersByTimeAsync(1_500);
    await expect(nobody).resolves.toBe("unavailable");
  });

  it("never throw into the player", async () => {
    const stop = onVizCommand(() => {
      throw new Error("broken");
    });
    await expect(runVizCommand(message({ action: "stop" }))).resolves.toBe("failed");
    stop();
    await expect(runVizCommand(message({ action: "from the future" }))).resolves.toBe("unavailable");
  });
});
