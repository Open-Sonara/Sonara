import { describe, expect, it } from "vitest";
import type { ThemeColors } from "@/lib/api/types";
import {
  accentCheck,
  appearanceFromCache,
  buildThemeCache,
  cachedAttributes,
  cachedBackground,
  checkText,
  computeAppearance,
  fontStack,
  MANAGED_VARIABLES,
  mixHex,
  OPTIONAL_TOKENS,
  parseThemeCache,
  themeTokens,
  radiusValue,
  readableShade,
  swatchColors,
  themeModesLabel,
  themeProblems,
  themeVariables,
  wcagContrast,
} from "./themes";

// The official Nocturne theme (dark only).
const NOCTURNE: ThemeColors = {
  background: "#110e17",
  surface: "#1e1928",
  surface_alt: "#2a2436",
  text: "#f6f3fd",
  text_muted: "#a8a3b3",
  accent: "#a58df3",
  accent_text: "#110e17",
  border: "#2c2638",
  danger: "#ff6b81",
  success: "#4ade80",
  warning: "#fbbf24",
  focus: "#c4b5fd",
};

describe("tokens → CSS variables", () => {
  it("maps all twelve tokens onto the app's variables", () => {
    const vars = themeVariables(NOCTURNE as unknown as Record<string, string>);
    expect(vars).toMatchObject({
      "--background": "#110e17",
      "--sidebar": "#110e17",
      "--surface": "#1e1928",
      "--card": "#1e1928",
      "--popover": "#1e1928",
      "--muted": "#2a2436",
      "--accent": "#2a2436",
      "--foreground": "#f6f3fd",
      "--muted-foreground": "#a8a3b3",
      "--brand": "#a58df3",
      "--brand-foreground": "#110e17",
      "--border": "#2c2638",
      "--input": "#2c2638",
      "--destructive": "#ff6b81",
      "--success": "#4ade80",
      "--warning": "#fbbf24",
      "--ring": "#c4b5fd",
    });
    expect(Object.keys(vars).every((k) => MANAGED_VARIABLES.includes(k))).toBe(true);
  });

  it("applies the active mode, and leaves Sonara's colors for a mode the theme lacks (radius and font still apply)", () => {
    const theme = { modes: { dark: NOCTURNE }, radius: 14, font: "serif" };
    const dark = computeAppearance(theme, "dark", null);
    expect(dark.vars["--background"]).toBe("#110e17");
    expect(dark.radius).toBe("14px");
    expect(dark.font).toMatch(/serif/);
    const light = computeAppearance(theme, "light", null);
    expect(light.vars).toEqual({});
    expect(light.radius).toBe("14px");
    expect(computeAppearance(null, "dark", null)).toEqual({ vars: {}, radius: null, font: null, accentSetAside: false });
  });

  it("keeps a custom accent on top of a theme only when it's readable on the theme's background", () => {
    const theme = { modes: { dark: NOCTURNE } };
    const readable = computeAppearance(theme, "dark", "#ab01e9");
    expect(readable.vars["--brand"]).toBe("#ab01e9");
    expect(readable.vars["--brand-foreground"]).toBe("#ffffff");
    expect(readable.accentSetAside).toBe(false);
    const faint = computeAppearance(theme, "dark", "#333333");
    expect(faint.vars["--brand"]).toBe("#a58df3");
    expect(faint.accentSetAside).toBe(true);
    // Without a theme the accent always applies (as before).
    expect(computeAppearance(null, "light", "#333333").vars["--brand"]).toBe("#333333");
  });

  it("gives a module theme's accent a readable text color when it has none", () => {
    const vars = computeAppearance({ modes: { dark: { accent: "#ffffff" } } }, "dark", null).vars;
    expect(vars["--brand-foreground"]).toBe("#0b0d10");
  });
});

describe("radius and font", () => {
  it("maps the radius (0–24 px) and the four fonts without downloads", () => {
    expect(radiusValue(0)).toBe("0px");
    expect(radiusValue(10.4)).toBe("10px");
    expect(radiusValue(40)).toBe("24px");
    expect(radiusValue(-3)).toBe("0px");
    expect(radiusValue(null)).toBeNull();
    expect(fontStack("system")).toBeNull();
    expect(fontStack("serif")).toMatch(/^ui-serif,.*serif$/);
    expect(fontStack("mono")).toMatch(/var\(--font-geist-mono\)/);
    expect(fontStack("rounded")).toMatch(/^ui-rounded/);
    expect(fontStack("comic")).toBeNull();
    expect(fontStack(null)).toBeNull();
  });
});

describe("contrast", () => {
  it("uses the server's WCAG formula, rounded to two decimals", () => {
    expect(wcagContrast("#ffffff", "#000000")).toBe(21);
    expect(wcagContrast("#000000", "#ffffff")).toBe(21);
    expect(wcagContrast("#ab01e9", "#0b0d10")).toBe(3.63);
    expect(wcagContrast("#a58df3", "#110e17")).toBe(7.01);
  });

  it("refuses accents below 3:1 and warns below 4.5:1", () => {
    expect(accentCheck("#333333", "#110e17")).toEqual({ ratio: 1.51, level: "refuse" });
    expect(accentCheck("#ab01e9", "#0b0d10")).toEqual({ ratio: 3.63, level: "warn" });
    expect(accentCheck("#a58df3", "#110e17")).toEqual({ ratio: 7.01, level: "ok" });
  });

  it("suggests a readable shade: lighter in dark mode, darker in light mode", () => {
    const dark = readableShade("#ab01e9", "#0b0d10", "dark")!;
    expect(dark).toBe("#bc34ed");
    expect(wcagContrast(dark, "#0b0d10")).toBeGreaterThanOrEqual(4.5);
    const light = readableShade("#ff7a45", "#f6f7f9", "light")!;
    expect(light).toBe("#b35530");
    expect(wcagContrast(light, "#f6f7f9")).toBeGreaterThanOrEqual(4.5);
    expect(readableShade("#a58df3", "#110e17", "dark")).toBe("#a58df3");
    // White can't reach 4.5:1 on a light background in "dark" direction.
    expect(readableShade("#eeeeee", "#ffffff", "dark")).toBeNull();
    expect(readableShade("nope", "#ffffff", "light")).toBeNull();
  });
});

describe("the cache applied before first paint", () => {
  it("round-trips the variables per mode, the radius and the font key", () => {
    const cache = buildThemeCache({ modes: { dark: NOCTURNE }, radius: 10, font: "rounded" }, "#ab01e9");
    expect(cache.modes.dark?.["--brand"]).toBe("#ab01e9");
    expect(cache.modes.light).toBeUndefined();
    expect(cache.font).toBe("rounded");
    const parsed = parseThemeCache(JSON.stringify(cache))!;
    expect(appearanceFromCache(parsed, "dark").vars["--background"]).toBe("#110e17");
    expect(appearanceFromCache(parsed, "dark").radius).toBe("10px");
    expect(appearanceFromCache(parsed, "light").vars).toEqual({});
    expect(buildThemeCache({ modes: { dark: NOCTURNE }, font: "comic" }, null).font).toBeNull();
  });

  it("ignores a broken or older cache and anything that isn't a managed color", () => {
    expect(parseThemeCache(null)).toBeNull();
    expect(parseThemeCache("{nope")).toBeNull();
    expect(parseThemeCache(JSON.stringify({ v: 0, modes: {} }))).toBeNull();
    // Phase 25's cache (v1) is read as missing: the theme is painted again once known, and cached as v2.
    expect(parseThemeCache(JSON.stringify({ v: 1, modes: {}, radius: null, font: null }))).toBeNull();
    const tampered = parseThemeCache(JSON.stringify({ v: 2, modes: { dark: { "--background": "red", "--evil": "#000000", "--brand": "#123456" } }, radius: null, font: null }))!;
    expect(appearanceFromCache(tampered, "dark").vars).toEqual({ "--brand": "#123456" });
  });

  it("v2 keeps the components' attributes and variables and the background images, and checks them on the way back", () => {
    const cache = buildThemeCache(null, null, {
      attrs: { "data-buttons-shape": "pill", "data-evil": "x y" },
      cvars: { "--ui-scale": "1.1" },
      backgrounds: { login: { url: "/api/v1/artwork/abc", fit: "cover", opacity: 0.6 }, main: { url: "https://elsewhere.example/x.png", fit: "top", opacity: 1 } },
    });
    expect(cache.v).toBe(2);
    expect(cache.modes).toEqual({});
    const parsed = parseThemeCache(JSON.stringify(cache))!;
    expect(cachedAttributes(parsed)).toEqual({ "data-buttons-shape": "pill" });
    expect(parsed.cvars).toEqual({ "--ui-scale": "1.1" });
    expect(cachedBackground(parsed, "login")).toEqual({ url: "/api/v1/artwork/abc", fit: "cover", opacity: 0.6 });
    // Only Sonara's own artwork addresses.
    expect(cachedBackground(parsed, "main")).toBeNull();
    expect(cachedBackground(parsed, "sidebar")).toBeNull();
  });
});

describe("optional tokens and the tokens components receive", () => {
  it("maps the optional tokens after the twelve, so a theme's sidebar color wins over its background", () => {
    const vars = themeVariables({ sidebar: "#000001", ...(NOCTURNE as unknown as Record<string, string>), glow: "#7c3aed", waveform_played: "#a58df3", waveform_rest: "#3a3448", player: "#0d0b12", panel: "#141019" });
    expect(vars["--background"]).toBe("#110e17");
    expect(vars["--sidebar"]).toBe("#000001");
    expect(vars["--player-bg"]).toBe("#0d0b12");
    expect(vars["--panel-bg"]).toBe("#141019");
    expect(vars["--glow"]).toBe("#7c3aed");
    expect(vars["--waveform-played"]).toBe("#a58df3");
    expect(vars["--waveform-rest"]).toBe("#3a3448");
  });

  it("keeps the player bar and panel on a theme's background unless it colors them", () => {
    const look = computeAppearance({ modes: { dark: { ...NOCTURNE, sidebar: "#0a080f" } } }, "dark", null);
    expect(look.vars["--sidebar"]).toBe("#0a080f");
    expect(look.vars["--player-bg"]).toBe("#110e17");
    expect(look.vars["--panel-bg"]).toBe("#110e17");
  });

  it("gives every token under the theme names, with fallbacks for the optional ones and Sonara's own for the built-in look", () => {
    const themed = themeTokens(NOCTURNE, "dark");
    expect(Object.keys(themed).sort()).toEqual([...Object.keys(NOCTURNE), ...OPTIONAL_TOKENS].sort());
    expect(themed.sidebar).toBe("#110e17");
    expect(themed.glow).toBe("#a58df3");
    expect(themed.waveform_played).toBe("#a58df3");
    expect(themed.waveform_rest).toBe(mixHex("#a8a3b3", "#110e17", 0.35));
    const own = themeTokens(null, "light");
    expect(own.background).toBe("#f6f7f9");
    expect(own.sidebar).toBe("#eff1f4");
    // What's painted: a custom accent applied over the theme.
    const painted = themeTokens(NOCTURNE, "dark", { accent: "#AB01E9", accentText: "#ffffff" });
    expect(painted.accent).toBe("#ab01e9");
    expect(painted.accent_text).toBe("#ffffff");
    expect(painted.glow).toBe("#ab01e9");
    // A module color set with a few tokens: the rest are Sonara's.
    expect(themeTokens({ background: "#101010", accent: "#22cc88" }, "dark").text).toBe("#e8ecf1");
  });

  it("mixes colors", () => {
    expect(mixHex("#ffffff", "#000000", 0.5)).toBe("#808080");
    expect(mixHex("#ff0000", "#0000ff", 1)).toBe("#ff0000");
  });
});

describe("wording", () => {
  it("says which modes a theme has and picks swatch colors", () => {
    expect(themeModesLabel({ dark: NOCTURNE, light: NOCTURNE })).toBe("Dark and light");
    expect(themeModesLabel({ dark: NOCTURNE })).toBe("Dark only");
    expect(themeModesLabel({ light: NOCTURNE })).toBe("Light only");
    expect(swatchColors({ dark: NOCTURNE }, "light")).toBe(NOCTURNE);
    expect(swatchColors({}, "dark")).toBeNull();
  });

  it("labels contrast checks and the server's 422 messages per failing pair", () => {
    expect(checkText({ foreground: "text_muted", background: "background", ratio: 2.1, minimum: 3 })).toBe("Muted text on Background: 2.1:1 (needs 3:1)");
    expect(
      themeProblems({
        "theme.modes.dark": ["text_muted on background is 2.1:1 (needs 3:1)", "accent_text on accent is 1.2:1 (needs 4.5:1)"],
        "theme.modes.light.accent": ["a #rrggbb color"],
        "theme.version": ["a version like 1.2.3"],
        theme: ["a JSON object"],
      }),
    ).toEqual([
      { field: "theme.modes.dark", label: "Dark colors", messages: ["text_muted on background is 2.1:1 (needs 3:1)", "accent_text on accent is 1.2:1 (needs 4.5:1)"] },
      { field: "theme.modes.light.accent", label: "Light colors · Accent", messages: ["a #rrggbb color"] },
      { field: "theme.version", label: "Version", messages: ["a version like 1.2.3"] },
      { field: "theme", label: "The theme", messages: ["a JSON object"] },
    ]);
  });
});
