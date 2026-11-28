import { safeStorage } from "@/lib/utils/safe-storage";
import { THEME_VARS_STORAGE_KEY } from "./theme-script";
import { appearanceFromCache, buildThemeCache, computeAppearance, MANAGED_VARIABLES, parseThemeCache, type ActiveTheme, type Appearance, type ColorMode } from "./themes";

interface AppearanceState {
  /** `undefined` until the themes list is known: the cached look (what the inline script painted) stays. */
  theme: ActiveTheme | null | undefined;
  accent: string | null;
  mode: ColorMode;
}

let state: AppearanceState = { theme: undefined, accent: null, mode: "dark" };
let last: Appearance | null = null;

/** The theme, accent and mode last painted (for the appearance settings' contrast checks). */
export function currentAppearance(): Appearance | null {
  return last;
}

/**
 * One place paints the theme: the ThemeProvider (mode and accent) and the ThemeBridge (the chosen theme) both call
 * this, so the result doesn't depend on which effect runs first.
 */
export function setAppearance(patch: Partial<AppearanceState>): void {
  state = { ...state, ...patch };
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  let appearance: Appearance;
  if (state.theme === undefined) {
    const cache = parseThemeCache(safeStorage.getItem(THEME_VARS_STORAGE_KEY));
    // The cache already holds the accent rule's result for the theme; a changed accent applies once the theme is known.
    const own = computeAppearance(null, state.mode, state.accent);
    if (!cache) appearance = own;
    else {
      const cached = appearanceFromCache(cache, state.mode);
      // A theme without this mode: Sonara's colors (and your accent), with the theme's radius and font.
      appearance = cache.modes[state.mode] ? cached : { ...own, radius: cached.radius, font: cached.font };
    }
  } else {
    appearance = computeAppearance(state.theme, state.mode, state.accent);
    if (state.theme) safeStorage.setItem(THEME_VARS_STORAGE_KEY, JSON.stringify(buildThemeCache(state.theme, state.accent)));
    else safeStorage.removeItem(THEME_VARS_STORAGE_KEY);
  }
  for (const name of MANAGED_VARIABLES) {
    if (appearance.vars[name]) root.style.setProperty(name, appearance.vars[name]);
    else root.style.removeProperty(name);
  }
  if (appearance.radius) root.style.setProperty("--radius", appearance.radius);
  else root.style.removeProperty("--radius");
  root.style.fontFamily = appearance.font ?? "";
  last = appearance;
}
