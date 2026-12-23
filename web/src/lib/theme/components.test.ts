import { describe, expect, it } from "vitest";
import type { ThemeComponents } from "@/lib/api/types";
import {
  cleanOverrides,
  COMPONENT_ATTRIBUTES,
  componentAttributes,
  differsFromDefaults,
  mergeComponents,
  overrideCount,
  parseComponentRef,
  readAppearancePrefs,
  resolveSeekStyle,
  seekWantsBars,
  SONARA_COMPONENTS,
  withOverride,
  withOverrides,
  writeAppearance,
} from "./components";

// What the server sends as GET /themes → defaults (services/themes.py → DEFAULT_COMPONENTS).
const SERVER_DEFAULTS = {
  seek_bar: { style: "plain", bars: 100, gap: 1, rounded: true, component: null, fallback: "plain" },
  player_bar: { layout: "standard", artwork: "rounded", background: "solid" },
  now_playing: { artwork: "rounded", chips: true, background: "none", artwork_component: null, visualizer: null, visualizer_preset: null, visualizer_palette: null, visualizer_transition: null },
  sidebar: { style: "solid", active: "tint", icons: true },
  cards: { artwork_radius: null, artists: "circle", shadow: "none", hover: "lift", titles: "below" },
  buttons: { shape: "rounded", style: "solid" },
  track_rows: { striped: false, artwork: true, numbers: true, hover: "tint" },
  headers: { style: "plain" },
  background: { style: "solid", gradient_angle: 180, component: null },
  typography: { heading_font: null, scale: 1, heading_weight: null, letter_spacing: "normal", uppercase_labels: false },
  effects: { glow: "none", blur: false, motion: "full", borders: "subtle", scrollbars: "default" },
  icons: { stroke: "regular" },
};

const theme = (patch: Partial<{ [P in keyof ThemeComponents]: Partial<ThemeComponents[P]> }>): ThemeComponents => mergeComponents(SONARA_COMPONENTS, patch);

describe("Sonara's own look", () => {
  it("matches the server's defaults", () => {
    expect(SONARA_COMPONENTS).toEqual(SERVER_DEFAULTS);
    expect(differsFromDefaults(SONARA_COMPONENTS)).toBe(false);
    expect(differsFromDefaults(theme({ buttons: { shape: "pill" } }))).toBe(true);
  });
});

describe("components → data attributes and CSS variables", () => {
  it("sets every attribute, with the theme's choices", () => {
    const c = theme({
      seek_bar: { style: "mirrored" },
      buttons: { shape: "pill", style: "outline" },
      cards: { shadow: "glow", artwork_radius: 20, titles: "overlay" },
      typography: { heading_font: "serif", scale: 1.1, heading_weight: 800, letter_spacing: "wide", uppercase_labels: true },
      effects: { glow: "strong", blur: true, motion: "reduced", borders: "strong", scrollbars: "thin" },
      icons: { stroke: "bold" },
      background: { style: "gradient", gradient_angle: 135 },
      sidebar: { style: "glass", active: "pill", icons: false },
      track_rows: { striped: true, numbers: false },
    });
    const { attrs, vars } = componentAttributes(c);
    expect(Object.keys(attrs).sort()).toEqual([...COMPONENT_ATTRIBUTES].sort());
    expect(attrs).toMatchObject({
      "data-buttons-shape": "pill",
      "data-buttons-style": "outline",
      "data-cards-shadow": "glow",
      "data-cards-radius": "custom",
      "data-cards-titles": "overlay",
      "data-heading-font": "serif",
      "data-heading-weight": "800",
      "data-letter-spacing": "wide",
      "data-uppercase-labels": "on",
      "data-ui-scale": "custom",
      "data-glow": "strong",
      "data-blur": "on",
      "data-motion": "reduced",
      "data-borders": "strong",
      "data-scrollbars": "thin",
      "data-icons": "bold",
      "data-bg": "gradient",
      "data-sidebar-style": "glass",
      "data-sidebar-active": "pill",
      "data-sidebar-icons": "off",
      "data-rows-striped": "on",
      "data-rows-numbers": "off",
    });
    expect(vars["--card-art-radius"]).toBe("20px");
    expect(vars["--ui-scale"]).toBe("1.1");
    expect(vars["--heading-font"]).toMatch(/serif/);
    expect(vars["--heading-weight"]).toBe("800");
    expect(vars["--icon-stroke"]).toBe("2.5");
    expect(vars["--bg-angle"]).toBe("135deg");
  });

  it("leaves Sonara's own values without variables (a null heading weight is Sonara's own; 700 is a choice)", () => {
    expect(componentAttributes(theme({ typography: { heading_weight: 700 } })).attrs["data-heading-weight"]).toBe("700");
    const { attrs, vars } = componentAttributes(SONARA_COMPONENTS);
    expect(attrs["data-heading-weight"]).toBe("theme");
    expect(attrs["data-heading-font"]).toBe("theme");
    expect(attrs["data-cards-radius"]).toBe("theme");
    expect(attrs["data-ui-scale"]).toBe("default");
    expect(vars).toEqual({ "--bg-angle": "180deg", "--icon-stroke": "2" });
  });

  it("keeps an image background solid when there's no image, and maps icon strokes", () => {
    const c = theme({ background: { style: "image" }, icons: { stroke: "thin" } });
    expect(componentAttributes(c).attrs["data-bg"]).toBe("solid");
    expect(componentAttributes(c, { hasMainImage: true }).attrs["data-bg"]).toBe("image");
    expect(componentAttributes(c).vars["--icon-stroke"]).toBe("1.5");
  });
});

describe("overrides", () => {
  it("merges a person's fields over the theme's, field by field", () => {
    const base = theme({ seek_bar: { style: "mirrored", bars: 120 }, buttons: { shape: "pill" } });
    const merged = mergeComponents(base, { seek_bar: { style: "dots" }, cards: { hover: "zoom" } });
    expect(merged.seek_bar).toEqual({ ...base.seek_bar, style: "dots" });
    expect(merged.buttons.shape).toBe("pill");
    expect(merged.cards.hover).toBe("zoom");
    // A null component reference is a choice ("none"), not a missing value.
    expect(mergeComponents(theme({ now_playing: { visualizer: "io.example.viz:bars" } }), { now_playing: { visualizer: null } }).now_playing.visualizer).toBeNull();
  });

  it("drops unknown parts, fields and values", () => {
    expect(cleanOverrides({ buttons: { shape: "blob", style: "soft" }, nope: { a: 1 }, cards: { artwork_radius: 99, shadow: "soft" }, typography: { scale: 1.1, heading_font: "comic" } })).toEqual({
      buttons: { style: "soft" },
      cards: { shadow: "soft" },
      typography: { scale: 1.1 },
    });
    expect(cleanOverrides("x")).toEqual({});
    // Scrollbars: thin, default or hidden.
    expect(cleanOverrides({ effects: { scrollbars: "hidden" } })).toEqual({ effects: { scrollbars: "hidden" } });
    expect(cleanOverrides({ effects: { scrollbars: "invisible" } })).toEqual({});
    expect(componentAttributes(mergeComponents(null, { effects: { scrollbars: "hidden" } })).attrs["data-scrollbars"]).toBe("hidden");
    // style "module" needs its component, and a component needs style "module".
    expect(cleanOverrides({ seek_bar: { style: "module" } })).toEqual({});
    expect(cleanOverrides({ seek_bar: { component: "io.example.x:bars", bars: 60 } })).toEqual({ seek_bar: { bars: 60 } });
    expect(cleanOverrides({ seek_bar: { style: "module", component: "io.example.x:bars" } })).toEqual({ seek_bar: { style: "module", component: "io.example.x:bars" } });
  });

  it("reads Phase 25's waveform switch as the plain seek bar unless a style is chosen", () => {
    expect(readAppearancePrefs({ waveform_seek: false }).overrides).toEqual({ seek_bar: { style: "plain" } });
    expect(readAppearancePrefs({ waveform_seek: false, appearance: { overrides: { seek_bar: { style: "dots" } } } }).overrides).toEqual({ seek_bar: { style: "dots" } });
    expect(readAppearancePrefs({ waveform_seek: true }).overrides).toEqual({});
    expect(readAppearancePrefs(null)).toEqual({ overrides: {}, customComponents: true });
    expect(readAppearancePrefs({ appearance: { custom_components: false } }).customComponents).toBe(false);
  });

  it("stores only the changed field, removes empty parts, and folds in the old switch", () => {
    const prefs = { waveform_seek: false, playback: { x: 1 } };
    const one = withOverride(prefs, "buttons", "shape", "pill");
    expect(one).toEqual({ playback: { x: 1 }, appearance: { overrides: { seek_bar: { style: "plain" }, buttons: { shape: "pill" } } } });
    const back = withOverride(withOverride(one, "seek_bar", "style", undefined), "buttons", "shape", undefined);
    expect(back).toEqual({ playback: { x: 1 } });
    const component = withOverrides({}, "seek_bar", { style: "module", component: "io.example.x:bars" });
    expect(component).toEqual({ appearance: { overrides: { seek_bar: { style: "module", component: "io.example.x:bars" } } } });
    // Another style drops the component.
    expect(withOverride(component, "seek_bar", "style", "thin")).toEqual({ appearance: { overrides: { seek_bar: { style: "thin" } } } });
    expect(overrideCount(readAppearancePrefs(one).overrides)).toBe(2);
  });

  it("Reset all keeps the custom components switch", () => {
    const prefs = { appearance: { overrides: { buttons: { shape: "pill" } }, custom_components: false } };
    expect(writeAppearance(prefs, { overrides: {}, customComponents: false })).toEqual({ appearance: { custom_components: false } });
    expect(writeAppearance(prefs, { overrides: {}, customComponents: true })).toEqual({});
  });
});

describe("the seek bar", () => {
  const seek = (patch: Partial<ThemeComponents["seek_bar"]>) => ({ ...SONARA_COMPONENTS.seek_bar, ...patch });
  it("falls back when there's no waveform or no component", () => {
    expect(resolveSeekStyle(seek({ style: "mirrored" }), { hasBars: true, componentAvailable: false })).toBe("mirrored");
    expect(resolveSeekStyle(seek({ style: "mirrored", fallback: "thin" }), { hasBars: false, componentAvailable: false })).toBe("thin");
    expect(resolveSeekStyle(seek({ style: "module", component: "io.example.x:bars", fallback: "waveform" }), { hasBars: true, componentAvailable: true })).toBe("module");
    expect(resolveSeekStyle(seek({ style: "module", component: "io.example.x:bars", fallback: "waveform" }), { hasBars: true, componentAvailable: false })).toBe("waveform");
    // A fallback that needs a waveform the track doesn't have: plain.
    expect(resolveSeekStyle(seek({ style: "module", component: "io.example.x:bars", fallback: "dots" }), { hasBars: false, componentAvailable: false })).toBe("plain");
    expect(resolveSeekStyle(seek({ style: "thin" }), { hasBars: false, componentAvailable: false })).toBe("thin");
  });

  it("knows when the waveform is worth fetching", () => {
    expect(seekWantsBars(seek({ style: "plain", fallback: "plain" }))).toBe(false);
    expect(seekWantsBars(seek({ style: "module", component: "a.b:c", fallback: "mirrored" }))).toBe(true);
    expect(seekWantsBars(seek({ style: "dots" }))).toBe(true);
  });

  it("parses component references", () => {
    expect(parseComponentRef("io.github.open-sonara.spectrum:bars")).toEqual({ moduleId: "io.github.open-sonara.spectrum", componentId: "bars" });
    expect(parseComponentRef("spectrum:bars")).toBeNull();
    expect(parseComponentRef(null)).toBeNull();
  });
});
