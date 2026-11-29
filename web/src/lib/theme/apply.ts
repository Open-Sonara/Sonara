import { safeStorage } from "@/lib/utils/safe-storage";
import { COMPONENT_ATTRIBUTES, COMPONENT_VARIABLES } from "./components";
import { THEME_VARS_STORAGE_KEY } from "./theme-script";
import {
  appearanceFromCache,
  buildThemeCache,
  cachedAttributes,
  computeAppearance,
  MANAGED_VARIABLES,
  parseThemeCache,
  type ActiveTheme,
  type Appearance,
  type ColorMode,
  type ThemeCache,
} from "./themes";

/** The components' paint: data attributes and CSS variables for <html> (see `componentAttributes`). */
export interface ComponentPaint {
  attrs: Record<string, string>;
  vars: Record<string, string>;
}

interface AppearanceState {
  /** `undefined` until the themes list is known: the cached look (what the inline script painted) stays. */
  theme: ActiveTheme | null | undefined;
  accent: string | null;
  mode: ColorMode;
  /** Phase 26: the components (theme + overrides); `undefined` until known, like `theme`. */
  components: ComponentPaint | undefined;
  /** Phase 26: background images per area, kept in the cache for the first paint and the sign-in page. */
  backgrounds: ThemeCache["backgrounds"];
  /** Whether there is anything to cache (a theme, overrides or images). */
  cache: boolean;
}

let state: AppearanceState = { theme: undefined, accent: null, mode: "dark", components: undefined, backgrounds: undefined, cache: false };
let last: Appearance | null = null;

/** The theme, accent and mode last painted (for the appearance settings' contrast checks). */
export function currentAppearance(): Appearance | null {
  return last;
}

/**
 * One place paints the theme: the ThemeProvider (mode and accent) and the ThemeBridge (the chosen theme, components
 * and backgrounds) both call this, so the result doesn't depend on which effect runs first.
 */
export function setAppearance(patch: Partial<AppearanceState>): void {
  state = { ...state, ...patch };
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  let appearance: Appearance;
  let paint: ComponentPaint | null = state.components ?? null;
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
    if (!paint && cache) paint = { attrs: cachedAttributes(cache), vars: cache.cvars ?? {} };
  } else {
    appearance = computeAppearance(state.theme, state.mode, state.accent);
    if (state.components !== undefined) {
      if (state.theme || state.cache) {
        const cache = buildThemeCache(state.theme, state.accent, { attrs: state.components.attrs, cvars: state.components.vars, backgrounds: state.backgrounds });
        safeStorage.setItem(THEME_VARS_STORAGE_KEY, JSON.stringify(cache));
      } else safeStorage.removeItem(THEME_VARS_STORAGE_KEY);
    }
  }
  for (const name of MANAGED_VARIABLES) {
    if (appearance.vars[name]) root.style.setProperty(name, appearance.vars[name]);
    else root.style.removeProperty(name);
  }
  if (appearance.radius) root.style.setProperty("--radius", appearance.radius);
  else root.style.removeProperty("--radius");
  root.style.fontFamily = appearance.font ?? "";
  if (paint) {
    for (const name of COMPONENT_ATTRIBUTES) {
      const value = paint.attrs[name];
      if (value) root.setAttribute(name, value);
      else root.removeAttribute(name);
    }
    for (const name of COMPONENT_VARIABLES) {
      const value = paint.vars[name];
      if (value) root.style.setProperty(name, value);
      else root.style.removeProperty(name);
    }
  }
  last = appearance;
}
