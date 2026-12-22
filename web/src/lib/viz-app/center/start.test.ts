import { describe, expect, it, vi } from "vitest";
import { canStartCollections, canStartPresets, onStarterChange, provideStarter, startCollection, startPreset } from "./start";

describe("starting from the center", () => {
  it("offers nothing to start until the player is there, then starts in it", async () => {
    expect(canStartPresets()).toBe(false);
    expect(await startPreset("builtin:aurora")).toBe(false);

    const heard = vi.fn();
    const stop = onStarterChange(heard);
    const preset = vi.fn();
    const collection = vi.fn();
    const takeBack = provideStarter(preset, collection);
    expect(heard).toHaveBeenCalledTimes(1);
    expect(canStartPresets()).toBe(true);
    expect(canStartCollections()).toBe(true);
    expect(await startPreset("builtin:aurora")).toBe(true);
    expect(preset).toHaveBeenCalledWith("builtin:aurora");
    expect(await startCollection("c1")).toBe(true);
    expect(collection).toHaveBeenCalledWith("c1");

    takeBack();
    expect(canStartPresets()).toBe(false);
    expect(await startCollection("c1")).toBe(false);
    stop();
  });

  it("keeps a newer player when an older one is taken back", () => {
    const older = provideStarter(vi.fn());
    const newer = provideStarter(vi.fn());
    older();
    expect(canStartPresets()).toBe(true);
    expect(canStartCollections()).toBe(false);
    newer();
    expect(canStartPresets()).toBe(false);
  });
});
