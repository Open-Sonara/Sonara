"use client";

import { Check, Puzzle } from "lucide-react";
import { SettingsSection } from "@/components/settings/settings-section";
import { useSavePreferences } from "@/components/settings/use-preferences";
import { Button } from "@/components/ui/button";
import { findTheme, parseThemeKey } from "@/lib/modules/modules";
import { cn } from "@/lib/utils";
import { useModuleExtensions } from "./use-extensions";

/** Settings → Appearance: themes offered by modules. */
export function ModuleThemesSection() {
  const extensions = useModuleExtensions();
  const { preferences, save, mutation } = useSavePreferences();
  const chosen = preferences?.preferences?.theme_module;
  const themes = (extensions.data?.items ?? []).flatMap((e) => e.themes.map((t) => ({ module: e.module, theme: t, key: `${e.module.id}:${t.id}` })));
  const stale = parseThemeKey(chosen) !== null && !findTheme(extensions.data?.items, chosen);
  if (themes.length === 0 && !stale) return null;
  const choose = (key: string | null) => {
    if (!preferences) return;
    const next = { ...preferences.preferences };
    if (key) next.theme_module = key;
    else delete next.theme_module;
    // A module theme replaces an installed theme (and the other way round).
    void save(key ? { preferences: next, theme_id: null } : { preferences: next }, { successMessage: key ? "Theme applied." : "Back to the default look." });
  };
  return (
    <SettingsSection title="Module themes" description="Color sets from the modules your administrator enabled. Saved to your account; the default look returns if a module goes away.">
      {stale && (
        <p className="rounded-xl border border-dashed p-3 text-sm text-muted-foreground" data-testid="module-theme-missing">
          The theme you chose isn’t available any more, so Sonara uses the default look.{" "}
          <Button variant="link" className="h-auto p-0" onClick={() => choose(null)}>
            Forget it
          </Button>
        </p>
      )}
      <ul className="grid gap-2 sm:grid-cols-2" data-testid="module-themes">
        {themes.map(({ module, theme, key }) => {
          const active = chosen === key;
          return (
            <li key={key} className={cn("grid gap-2 rounded-xl border p-3", active && "border-brand")}>
              <div className="flex min-w-0 items-baseline gap-2">
                <span className="min-w-0 truncate text-sm font-medium">{theme.name}</span>
                <span className="text-xs text-muted-foreground">{theme.mode === "dark" ? "Dark" : "Light"}</span>
                <span className="ml-auto flex shrink-0 items-center gap-1 text-xs text-muted-foreground">
                  <Puzzle className="size-3.5" aria-hidden /> {module.name}
                </span>
              </div>
              <div className="flex flex-wrap gap-1" aria-label={`Colors: ${Object.keys(theme.colors).join(", ")}`} role="img">
                {Object.entries(theme.colors).map(([name, color]) => (
                  <span key={name} className="size-6 rounded-md border" style={{ background: color }} title={`${name} ${color}`} />
                ))}
              </div>
              <div>
                {active ? (
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="flex items-center gap-1 text-xs font-medium text-brand-text">
                      <Check className="size-3.5" aria-hidden /> In use
                    </span>
                    <Button size="sm" variant="ghost" disabled={mutation.isPending} onClick={() => choose(null)}>
                      Use the default look
                    </Button>
                  </span>
                ) : (
                  <Button size="sm" variant="outline" disabled={mutation.isPending} onClick={() => choose(key)} aria-label={`Use ${theme.name}`}>
                    Use this theme
                  </Button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </SettingsSection>
  );
}
