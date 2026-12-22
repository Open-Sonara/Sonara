import { describe, expect, it } from "vitest";
import type { ThemeComponents } from "@/lib/api/types";
import { canInstallRequirements, componentsSummary, moduleResultText, requirementBadge, requirementHref, unmetRequirements } from "./theme-admin";

const DEFAULTS: ThemeComponents = {
  seek_bar: { style: "waveform", bars: 100, gap: 1, rounded: true, component: null, fallback: "plain" },
  player_bar: { layout: "standard", artwork: "rounded", background: "solid" },
  now_playing: { artwork: "rounded", chips: true, background: "none", artwork_component: null, visualizer: null, visualizer_preset: null, visualizer_palette: null, visualizer_transition: null },
  sidebar: { style: "solid", active: "tint", icons: true },
  cards: { artwork_radius: null, artists: "circle", shadow: "none", hover: "lift", titles: "below" },
  buttons: { shape: "rounded", style: "solid" },
  track_rows: { striped: false, artwork: true, numbers: true, hover: "tint" },
  headers: { style: "plain" },
  background: { style: "solid", gradient_angle: 180, component: null },
  typography: { heading_font: null, scale: 1, heading_weight: 700, letter_spacing: "normal", uppercase_labels: false },
  effects: { glow: "none", blur: false, motion: "full", borders: "subtle", scrollbars: "default" },
  icons: { stroke: "regular" },
};

describe("the parts a theme changes", () => {
  it("lists only what differs from Sonara's own look, main choice first", () => {
    const theme: ThemeComponents = {
      ...DEFAULTS,
      seek_bar: { ...DEFAULTS.seek_bar, bars: 120, gap: 2, style: "mirrored" },
      buttons: { shape: "pill", style: "solid" },
      cards: { ...DEFAULTS.cards, shadow: "glow", artwork_radius: 16 },
      typography: { ...DEFAULTS.typography, heading_font: "serif", uppercase_labels: true, scale: 1.1 },
      now_playing: { ...DEFAULTS.now_playing, visualizer: "io.github.open-sonara.spectrum:spectrum", visualizer_preset: "builtin:aurora", visualizer_palette: "artwork" },
      background: { ...DEFAULTS.background, style: "gradient", gradient_angle: 135 },
    };
    expect(componentsSummary(theme, DEFAULTS)).toEqual([
      { part: "seek_bar", label: "Seek bar", text: "mirrored, 120 bars, gap 2 px" },
      { part: "now_playing", label: "Now Playing", text: "visualizer io.github.open-sonara.spectrum:spectrum" },
      { part: "cards", label: "Cards", text: "artwork radius 16 px, shadow glow" },
      { part: "buttons", label: "Buttons", text: "pill" },
      { part: "background", label: "Background", text: "gradient, angle 135°" },
      { part: "typography", label: "Typography", text: "heading font serif, scale ×1.1, uppercase labels on" },
    ]);
  });

  it("is empty for Sonara's own look, or when there's nothing to compare with", () => {
    expect(componentsSummary(DEFAULTS, DEFAULTS)).toEqual([]);
    expect(componentsSummary(DEFAULTS, undefined)).toEqual([]);
    expect(componentsSummary(undefined, DEFAULTS)).toEqual([]);
  });
});

describe("required modules", () => {
  it("say their status and where to go", () => {
    expect(requirementBadge({ status: "enabled", minimum_version: null })).toEqual({ label: "Enabled", tone: "good" });
    expect(requirementBadge({ status: "installed", minimum_version: null }).tone).toBe("warning");
    expect(requirementBadge({ status: "outdated", minimum_version: "1.2.0" }).label).toBe("Needs 1.2.0 or newer");
    expect(requirementBadge({ status: "missing", minimum_version: null })).toEqual({ label: "Not installed", tone: "bad" });
    expect(requirementHref({ id: "io.github.x.spectrum", status: "installed" })).toBe("/settings/modules/io.github.x.spectrum");
    expect(requirementHref({ id: "io.github.x.spectrum", status: "missing" })).toBe("/settings/modules?tab=directory&module=io.github.x.spectrum");
  });

  it("are unmet unless enabled, and can be installed along when missing or too old and in the registry", () => {
    expect(unmetRequirements([{ status: "enabled" }, { status: "installed" }, { status: "missing" }])).toEqual([{ status: "installed" }, { status: "missing" }]);
    expect(unmetRequirements(undefined)).toEqual([]);
    const req = (status: "enabled" | "installed" | "outdated" | "missing", in_registry: boolean) => ({ id: "a.b.c", minimum_version: null, status, installed_version: null, in_registry, name: null, registry_version: null, official: false });
    expect(canInstallRequirements({ requires: [req("missing", true)] })).toBe(true);
    expect(canInstallRequirements({ requires: [req("outdated", true)] })).toBe(true);
    expect(canInstallRequirements({ requires: [req("missing", false), req("installed", true), req("enabled", true)] })).toBe(false);
  });

  it("explain what installing them along did", () => {
    expect(moduleResultText({ id: "a", action: "installed", status: "registered", version: "1.0.0", needs_review: ["ui:custom_code"] })).toEqual({ text: "Installed 1.0.0, switched off", tone: "good" });
    expect(moduleResultText({ id: "a", action: "updated", status: "enabled", version: "1.1.0" }).text).toBe("Updated to 1.1.0");
    expect(moduleResultText({ id: "a", action: "already_installed", status: "enabled" }).text).toBe("Already installed and enabled");
    expect(moduleResultText({ id: "a", action: "already_installed", status: "installed" }).tone).toBe("warning");
    expect(moduleResultText({ id: "a", action: "not_in_registry", status: "missing" }).tone).toBe("bad");
  });
});
