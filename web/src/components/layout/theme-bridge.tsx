"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo } from "react";
import { useModuleExtensions } from "@/components/modules/use-extensions";
import { themesApi } from "@/lib/api/endpoints";
import type { ComponentOverrides, Theme, ThemeArea, ThemeBackground, ThemeComponents } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { findTheme } from "@/lib/modules/modules";
import { setAppearance } from "@/lib/theme/apply";
import { componentAttributes, differsFromDefaults, mergeComponents, readAppearancePrefs, SONARA_COMPONENTS } from "@/lib/theme/components";
import { computeAppearance, radiusValue, themeTokens, type ActiveTheme, type ColorMode } from "@/lib/theme/themes";
import { backgroundImageStyle } from "@/lib/theme/header-art";
import { cn } from "@/lib/utils";

export { backgroundImageStyle };
import { useTheme } from "./theme-provider";

export const THEMES_KEY = ["themes"] as const;

/** Installed themes (`GET /themes`); administrators also get switched-off ones. */
export function useThemes(enabled = true) {
  const { user } = useAuth();
  return useQuery({ queryKey: THEMES_KEY, queryFn: themesApi.list, enabled: enabled && Boolean(user), staleTime: 5 * 60_000 });
}

/** The installed theme you chose, when it's installed and switched on (otherwise Sonara's own colors). */
export function useActiveTheme(): { theme: Theme | null; chosenId: string | null; loading: boolean; mode: ColorMode } {
  const { preferences } = useAuth();
  const { resolvedTheme } = useTheme();
  const chosenId = preferences?.theme_id ?? null;
  const themes = useThemes(Boolean(chosenId));
  const theme = chosenId ? (themes.data?.items.find((t) => t.id === chosenId && t.enabled) ?? null) : null;
  return { theme, chosenId, loading: Boolean(chosenId) && themes.isPending, mode: resolvedTheme };
}

export interface ResolvedAppearance {
  /** False until the chosen theme (and module theme) are known. */
  ready: boolean;
  mode: ColorMode;
  /** The installed theme in use (null: Sonara's own colors or a module color set). */
  theme: Theme | null;
  /** What's painted: an installed theme or a module theme's colors. */
  active: ActiveTheme | null;
  /** The theme's components (or Sonara's own) before the person's overrides. */
  base: ThemeComponents;
  overrides: ComponentOverrides;
  /** Every part as shown: the theme's components with the person's overrides. */
  components: ThemeComponents;
  /** "Custom components from modules" (preferences.appearance.custom_components). */
  customComponents: boolean;
  /** Background images per area, when the theme covers the active mode. */
  backgrounds: Partial<Record<ThemeArea, ThemeBackground>>;
  /** Every token under the theme names (the twelve and the optional ones), for custom components. */
  tokens: Record<string, string>;
  /** Corner radius in pixels. */
  radius: number;
  font: string;
}

/**
 * The look in use: the chosen theme (an installed one wins over a module color set), its components with the
 * person's overrides, and the tokens custom components receive. Everything here comes from cached queries.
 */
export function useAppearance(): ResolvedAppearance {
  const { preferences } = useAuth();
  const { resolvedTheme: mode, accent } = useTheme();
  const chosenId = preferences?.theme_id ?? null;
  const moduleKey = preferences?.preferences?.theme_module;
  const themes = useThemes(Boolean(chosenId));
  const extensions = useModuleExtensions();
  const ready = Boolean(preferences) && (!chosenId || !themes.isPending) && (!moduleKey || !extensions.isPending);
  const installed = chosenId ? (themes.data?.items.find((t) => t.id === chosenId && t.enabled) ?? null) : null;
  const extensionItems = extensions.data?.items;
  const moduleTheme = useMemo(() => (!installed ? findTheme(extensionItems, moduleKey) : null), [installed, extensionItems, moduleKey]);
  const prefs = preferences?.preferences;
  const defaults = themes.data?.defaults;
  return useMemo(() => {
    const active: ActiveTheme | null = installed
      ? { modes: installed.modes, radius: installed.radius, font: installed.font }
      : moduleTheme
        ? { modes: { [moduleTheme.theme.mode === "light" ? "light" : "dark"]: moduleTheme.theme.colors } }
        : null;
    const { overrides, customComponents } = readAppearancePrefs(prefs);
    const base = mergeComponents(installed?.components ?? defaults ?? SONARA_COMPONENTS, null);
    const components = mergeComponents(base, overrides);
    const covers = Boolean(installed?.modes[mode]);
    const backgrounds: Partial<Record<ThemeArea, ThemeBackground>> = {};
    if (installed && covers) {
      for (const [area, b] of Object.entries(installed.backgrounds ?? {})) if (b?.url) backgrounds[area as ThemeArea] = b;
      if (!backgrounds.main && installed.background_url) backgrounds.main = { url: installed.background_url, fit: "top", opacity: 1 };
    }
    const painted = computeAppearance(active, mode, accent);
    const tokens = themeTokens(active?.modes[mode], mode, { accent: painted.vars["--brand"], accentText: painted.vars["--brand-foreground"] });
    const radius = Number.parseInt(radiusValue(active?.radius) ?? "10", 10);
    return { ready, mode, theme: installed, active, base, overrides, components, customComponents, backgrounds, tokens, radius, font: active?.font ?? "system" };
  }, [ready, mode, accent, installed, moduleTheme, prefs, defaults]);
}

/**
 * Paints the chosen theme: an installed theme (`theme_id`) first, otherwise a module theme, with the components
 * (theme + overrides) as root attributes and variables. Until the theme is known, the look the inline script
 * restored from the cache stays, so nothing flashes.
 */
export function ThemeBridge() {
  const look = useAppearance();
  const hasMainImage = Boolean(look.backgrounds.main);
  const signature = look.ready
    ? JSON.stringify({
        theme: look.active,
        paint: componentAttributes(look.components, { hasMainImage }),
        backgrounds: look.theme?.backgrounds ?? (look.theme?.background_url ? { main: { url: look.theme.background_url, fit: "top", opacity: 1 } } : undefined),
        cache: Boolean(look.active) || differsFromDefaults(look.components),
      })
    : null;
  useEffect(() => {
    if (signature === null) return;
    const value = JSON.parse(signature) as {
      theme: ActiveTheme | null;
      paint: { attrs: Record<string, string>; vars: Record<string, string> };
      backgrounds?: Record<string, ThemeBackground>;
      cache: boolean;
    };
    setAppearance({ theme: value.theme, components: value.paint, backgrounds: value.backgrounds, cache: value.cache || Boolean(value.backgrounds) });
    const root = document.documentElement;
    if (value.theme) root.dataset.moduleTheme = "on";
    else delete root.dataset.moduleTheme;
  }, [signature]);
  return null;
}

/**
 * An area's background image from the active theme (sidebar, player, panel, login), behind the area's content, with
 * the theme's opacity on the image only. The area must be `relative`; its children stack above (`isolate`).
 */
export function ThemeAreaBackground({ area, className }: { area: Exclude<ThemeArea, "main">; className?: string }) {
  const { backgrounds } = useAppearance();
  const b = backgrounds[area];
  if (!b) return null;
  return <div aria-hidden className={cn("pointer-events-none absolute inset-0 -z-10", className)} style={backgroundImageStyle(b)} data-testid={`theme-background-${area}`} />;
}

/**
 * The main area's background image. `top` (Phase 25's look) sits at the top of the page content, full width, and
 * scrolls with it (Nocturne's violet glow fading into its background); `cover`, `contain` and `tile` fill the visible
 * area behind the content and stay put.
 */
export function ThemeBackdrop({ scroller = false }: { scroller?: boolean }) {
  const { backgrounds } = useAppearance();
  const b = backgrounds.main;
  if (!b) return null;
  const top = b.fit === "top";
  // The scrolling `top` image lives inside <main>; the others in the non-scrolling wrapper around it.
  if (top !== scroller) return null;
  if (top)
    return (
      // eslint-disable-next-line @next/next/no-img-element -- stored theme artwork from Sonara itself; a plain decorative image
      <img
        src={b.url}
        alt=""
        aria-hidden
        className="pointer-events-none absolute inset-x-0 top-0 -z-0 w-full select-none"
        style={{ opacity: b.opacity }}
        draggable={false}
        data-testid="theme-backdrop"
      />
    );
  return <div aria-hidden className="pointer-events-none absolute inset-0" style={backgroundImageStyle(b)} data-testid="theme-backdrop" />;
}
