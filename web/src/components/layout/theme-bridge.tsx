"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo } from "react";
import { useModuleExtensions } from "@/components/modules/use-extensions";
import { themesApi } from "@/lib/api/endpoints";
import type { Theme } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { findTheme } from "@/lib/modules/modules";
import { setAppearance } from "@/lib/theme/apply";
import type { ActiveTheme, ColorMode } from "@/lib/theme/themes";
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

/**
 * Paints the chosen theme: an installed theme (`theme_id`) first, otherwise a module theme. Until the theme is known,
 * the look the inline script restored from the cache stays, so nothing flashes.
 */
export function ThemeBridge() {
  const { preferences } = useAuth();
  const chosenId = preferences?.theme_id ?? null;
  const moduleKey = preferences?.preferences?.theme_module;
  const themes = useThemes(Boolean(chosenId));
  const extensions = useModuleExtensions();
  const ready = Boolean(preferences) && (!chosenId || !themes.isPending) && (!moduleKey || !extensions.isPending);
  const installed = chosenId ? (themes.data?.items.find((t) => t.id === chosenId && t.enabled) ?? null) : null;
  const moduleTheme = !installed ? findTheme(extensions.data?.items, moduleKey) : null;
  const active: ActiveTheme | null = useMemo(() => {
    if (installed) return { modes: installed.modes, radius: installed.radius, font: installed.font };
    if (moduleTheme) return { modes: { [moduleTheme.theme.mode === "light" ? "light" : "dark"]: moduleTheme.theme.colors } };
    return null;
  }, [installed, moduleTheme]);
  const signature = ready ? JSON.stringify(active) : null;
  useEffect(() => {
    if (signature === null) return;
    setAppearance({ theme: JSON.parse(signature) as ActiveTheme | null });
    const root = document.documentElement;
    if (signature !== "null") root.dataset.moduleTheme = "on";
    else delete root.dataset.moduleTheme;
  }, [signature]);
  return null;
}

/**
 * The active theme's background image at the top of the page content: full width, no repeat, behind the content, and
 * scrolling with it. Nocturne uses it for a violet glow fading into its background.
 */
export function ThemeBackdrop() {
  const { theme, mode } = useActiveTheme();
  if (!theme?.background_url || !theme.modes[mode]) return null;
  return (
    // eslint-disable-next-line @next/next/no-img-element -- stored theme artwork from Sonara itself; a plain decorative image
    <img
      src={theme.background_url}
      alt=""
      aria-hidden
      className="pointer-events-none absolute inset-x-0 top-0 -z-0 w-full select-none"
      draggable={false}
      data-testid="theme-backdrop"
    />
  );
}
