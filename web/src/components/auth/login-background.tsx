"use client";

import { useMemo, useSyncExternalStore } from "react";
import { backgroundImageStyle } from "@/lib/theme/header-art";
import { THEME_VARS_STORAGE_KEY } from "@/lib/theme/theme-script";
import { cachedBackground, parseThemeCache } from "@/lib/theme/themes";
import { safeStorage } from "@/lib/utils/safe-storage";

const subscribe = (onChange: () => void) => {
  window.addEventListener("storage", onChange);
  return () => window.removeEventListener("storage", onChange);
};

/**
 * The sign-in page's background image (`backgrounds.login`) from the theme cached on this device: nobody is signed
 * in yet, so the theme last used here decides. Nothing without a cached theme or image.
 */
export function LoginBackground() {
  const raw = useSyncExternalStore(subscribe, () => safeStorage.getItem(THEME_VARS_STORAGE_KEY), () => null);
  const background = useMemo(() => cachedBackground(parseThemeCache(raw), "login"), [raw]);
  if (!background) return null;
  return <div aria-hidden className="pointer-events-none absolute inset-0" style={backgroundImageStyle(background)} data-testid="login-background" />;
}
