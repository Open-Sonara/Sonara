import { describe, expect, it } from "vitest";
import { readable, themeVisualizer, themeVisualizerParts } from "./theme-words";

describe("what a theme gives the visualizer", () => {
  it("is nothing when the theme sets nothing for it", () => {
    expect(themeVisualizer(undefined)).toBeNull();
    expect(themeVisualizer({ visualizer: "io.example.viz:bars", visualizer_preset: null, visualizer_palette: null, visualizer_transition: null })).toBeNull();
  });

  it("says the preset, the colors and the transition", () => {
    const facts = themeVisualizer({ visualizer_preset: "builtin:neon-city", visualizer_palette: "artwork", visualizer_transition: "cross_fade" })!;
    expect(themeVisualizerParts(facts, null, null)).toEqual(["begins with Neon city", "uses the colors of the cover", "changes presets with “cross fade”"]);
    expect(themeVisualizerParts(facts, "Neon City", null)[0]).toBe("begins with Neon City");
  });

  it("names a template the theme suggests instead of a built-in preset", () => {
    const facts = themeVisualizer({ visualizer_preset: "io.example.calm-waves" })!;
    expect(facts).toMatchObject({ preset: null, template: "io.example.calm-waves" });
    expect(themeVisualizerParts(facts, null, "Calm waves")).toEqual(["suggests the preset Calm waves, offered to people who use the theme"]);
  });

  it("reads an id", () => {
    expect(readable("builtin:vu-meters")).toBe("Vu meters");
  });
});
