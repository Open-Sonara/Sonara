"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { ThemeMode } from "@/lib/api/types";
import { DEFAULT_ACCENT, foregroundForAccent, isHexColor } from "@/lib/theme/color";
import { ACCENT_STORAGE_KEY, THEME_STORAGE_KEY } from "@/lib/theme/theme-script";
import { safeStorage } from "@/lib/utils/safe-storage";

type ResolvedTheme = "dark" | "light";

interface ThemeContextValue {
  theme: ThemeMode;
  resolvedTheme: ResolvedTheme;
  /** `null` means the default accent. */
  accent: string | null;
  setTheme: (theme: ThemeMode) => void;
  /** `persist: false` previews a colour without caching it for the next page load. */
  setAccent: (accent: string | null, options?: { persist?: boolean }) => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

function readStoredTheme(): ThemeMode {
  const stored = safeStorage.getItem(THEME_STORAGE_KEY);
  return stored === "light" || stored === "system" || stored === "dark" ? stored : "dark";
}

function readStoredAccent(): string | null {
  const stored = safeStorage.getItem(ACCENT_STORAGE_KEY);
  return isHexColor(stored) ? stored : null;
}

function systemPrefersLight(): boolean {
  return typeof window !== "undefined" && window.matchMedia?.("(prefers-color-scheme: light)").matches === true;
}

function resolve(theme: ThemeMode, prefersLight: boolean): ResolvedTheme {
  if (theme === "system") return prefersLight ? "light" : "dark";
  return theme;
}

function applyTheme(resolved: ResolvedTheme) {
  const root = document.documentElement;
  root.classList.toggle("dark", resolved === "dark");
  root.setAttribute("data-theme", resolved);
  root.style.colorScheme = resolved;
}

function applyAccent(accent: string | null) {
  const root = document.documentElement;
  if (accent && isHexColor(accent)) {
    root.style.setProperty("--brand", accent);
    root.style.setProperty("--brand-foreground", foregroundForAccent(accent));
  } else {
    root.style.removeProperty("--brand");
    root.style.removeProperty("--brand-foreground");
  }
}

/**
 * Theme + accent state. The inline script in the root layout applies the
 * cached values before paint; this provider keeps them in sync afterwards and
 * mirrors changes to localStorage. The server-side preferences remain the
 * source of truth (see PreferencesSync in the auth provider).
 */
export function ThemeProvider({ children }: { children: ReactNode }) {
  // Lazy initialisers read the same storage as the inline script, so the
  // first client render matches the DOM the script already adjusted.
  // Nothing rendered during hydration depends on these values (the app shell
  // renders behind client-side gating), so reading storage here is safe.
  const [theme, setThemeState] = useState<ThemeMode>(() =>
    typeof window === "undefined" ? "dark" : readStoredTheme(),
  );
  const [accent, setAccentState] = useState<string | null>(() =>
    typeof window === "undefined" ? null : readStoredAccent(),
  );
  const [prefersLight, setPrefersLight] = useState(systemPrefersLight);

  useEffect(() => {
    const media = window.matchMedia?.("(prefers-color-scheme: light)");
    if (!media) return;
    const onChange = (event: MediaQueryListEvent) => setPrefersLight(event.matches);
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);

  const resolvedTheme = resolve(theme, prefersLight);

  useEffect(() => {
    applyTheme(resolvedTheme);
  }, [resolvedTheme]);

  useEffect(() => {
    applyAccent(accent);
  }, [accent]);

  const setTheme = useCallback((next: ThemeMode) => {
    setThemeState(next);
    safeStorage.setItem(THEME_STORAGE_KEY, next);
  }, []);

  const setAccent = useCallback((next: string | null, { persist = true }: { persist?: boolean } = {}) => {
    const value = next && isHexColor(next) ? next.toLowerCase() : null;
    setAccentState(value);
    if (!persist) return;
    if (value) safeStorage.setItem(ACCENT_STORAGE_KEY, value);
    else safeStorage.removeItem(ACCENT_STORAGE_KEY);
  }, []);

  const value = useMemo(
    () => ({ theme, resolvedTheme, accent, setTheme, setAccent }),
    [theme, resolvedTheme, accent, setTheme, setAccent],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  const context = useContext(ThemeContext);
  if (!context) throw new Error("useTheme must be used inside ThemeProvider");
  return context;
}

export function effectiveAccent(accent: string | null): string {
  return accent ?? DEFAULT_ACCENT;
}
