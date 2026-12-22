"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { useActiveTheme, useThemes } from "@/components/layout/theme-bridge";
import { useTheme } from "@/components/layout/theme-provider";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { registryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { TemplateApplyResult, Theme, ThemeColors } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { appliedLink, templateKindLabel } from "@/lib/templates/templates";
import { WORKSPACE_KEY } from "@/lib/workspace/use-workspace";
import { ThemeVisualizer } from "@/components/visualizer/theme/theme-visualizer";
import { cn } from "@/lib/utils";
import { SONARA_COLORS, swatchColors, themeModesLabel, type ColorMode } from "@/lib/theme/themes";
import { SettingsSection } from "./settings-section";
import { useSavePreferences } from "./use-preferences";

/** A small picture of the window in a theme's colors: sidebar, a card, text and the accent. */
export function ThemeSwatch({ colors, radius, className }: { colors: ThemeColors; radius?: number; className?: string }) {
  const r = typeof radius === "number" ? Math.min(12, radius) : 8;
  return (
    <div aria-hidden className={cn("flex h-20 overflow-hidden border", className)} style={{ background: colors.background, borderColor: colors.border, borderRadius: r }}>
      <div className="flex w-1/4 flex-col gap-1.5 p-2" style={{ background: colors.background, borderRight: `1px solid ${colors.border}` }}>
        <span className="h-1.5 w-3/4 rounded-full" style={{ background: colors.accent }} />
        <span className="h-1.5 w-full rounded-full" style={{ background: colors.text_muted, opacity: 0.6 }} />
        <span className="h-1.5 w-2/3 rounded-full" style={{ background: colors.text_muted, opacity: 0.6 }} />
      </div>
      <div className="flex flex-1 flex-col gap-1.5 p-2">
        <span className="h-2 w-1/2 rounded-full" style={{ background: colors.text }} />
        <div className="flex flex-1 items-end gap-1.5 p-1.5" style={{ background: colors.surface, borderRadius: Math.max(2, r - 2) }}>
          <span className="h-3 w-10 rounded-full" style={{ background: colors.accent }} />
          <span className="h-1.5 flex-1 rounded-full" style={{ background: colors.surface_alt }} />
        </div>
      </div>
    </div>
  );
}

function ThemePreview({ theme, mode }: { theme: Theme; mode: ColorMode }) {
  const colors = swatchColors(theme.modes, mode);
  if (theme.preview_url) {
    // eslint-disable-next-line @next/next/no-img-element -- the theme's preview image, stored by Sonara as artwork
    return <img src={theme.preview_url} alt="" aria-hidden className="h-20 w-full rounded-lg border object-cover" loading="lazy" />;
  }
  return colors ? <ThemeSwatch colors={colors} radius={theme.radius} /> : <div aria-hidden className="h-20 rounded-lg border bg-muted" />;
}

/** One suggested template: its name from the registry and an Apply button (left out when the registry lacks it). */
function SuggestionRow({ theme, templateId, onDone }: { theme: Theme; templateId: string; onDone: () => void }) {
  const queryClient = useQueryClient();
  const template = useQuery({ queryKey: ["registry", "template", templateId], queryFn: () => registryApi.template(templateId), retry: false, staleTime: 10 * 60_000 });
  const [result, setResult] = useState<TemplateApplyResult | null>(null);
  const apply = useMutation({
    mutationFn: () => registryApi.applyTemplate(templateId),
    onSuccess: (r) => {
      setResult(r);
      if (r.kind === "layout") void queryClient.invalidateQueries({ queryKey: WORKSPACE_KEY });
      if (r.kind === "smart_playlist") void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t apply the template.")),
  });
  if (!template.data) return null;
  const t = template.data;
  if (result) {
    const link = appliedLink(result);
    return (
      <p className="text-sm" role="status" data-testid="theme-suggestion-applied">
        {link.message}{" "}
        <Link href={link.href} className="font-medium underline-offset-4 hover:underline">
          {link.label}
        </Link>
      </p>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-3" data-testid="theme-suggestion">
      <p className="min-w-0 flex-1 text-sm">
        {theme.name} pairs with the {t.name} {templateKindLabel(t.kind).toLowerCase()}.
      </p>
      <Button size="sm" disabled={!t.can_apply || apply.isPending} onClick={() => apply.mutate()} aria-label={`Apply ${t.name}`}>
        {apply.isPending ? "Applying…" : "Apply"}
      </Button>
      {!t.can_apply && <span className="w-full text-xs text-muted-foreground">Your role can’t apply this kind of template.</span>}
    </div>
  );
}

/** When the chosen theme suggests templates (a layout made for it…), offer them, if the registry has them. */
function ThemeSuggestions({ theme }: { theme: Theme }) {
  const { user } = useAuth();
  const [dismissed, setDismissed] = useState(false);
  const ids = (theme.suggests ?? []).filter((s) => s.type === "template").map((s) => s.id);
  if (dismissed || ids.length === 0 || !hasPermission(user, "library.view")) return null;
  return (
    <div className="grid gap-2 rounded-xl border bg-muted/30 p-3" aria-label={`Goes with ${theme.name}`} role="group" data-testid="theme-suggestions">
      {ids.map((id) => (
        <SuggestionRow key={id} theme={theme} templateId={id} onDone={() => undefined} />
      ))}
      <Button size="sm" variant="ghost" className="justify-self-start" onClick={() => setDismissed(true)}>
        Not now
      </Button>
    </div>
  );
}

/**
 * Settings → Appearance: installed themes. "Sonara" (the built-in colors) comes first; a theme follows the
 * dark/light/system choice, and a theme without that mode uses Sonara's colors for it.
 */
export function ThemesSection() {
  const themes = useThemes();
  const { resolvedTheme, accent } = useTheme();
  const { preferences, save, mutation } = useSavePreferences();
  const { chosenId } = useActiveTheme();
  const items = (themes.data?.items ?? []).filter((t) => t.enabled);
  const missing = Boolean(chosenId) && themes.isSuccess && !items.some((t) => t.id === chosenId);
  const current = missing ? null : chosenId;

  const choose = (id: string | null) => {
    if (!preferences || id === current) return;
    // An installed theme replaces a module theme.
    const extra = preferences.preferences?.theme_module !== undefined && id ? { preferences: Object.fromEntries(Object.entries(preferences.preferences).filter(([k]) => k !== "theme_module")) } : {};
    const name = id ? items.find((t) => t.id === id)?.name : "Sonara";
    void save({ theme_id: id, ...extra }, { successMessage: `${name ?? "The theme"} is in use.` });
  };

  const selectedTheme = current ? (items.find((t) => t.id === current) ?? null) : null;
  const options: { id: string | null; name: string; theme: Theme | null }[] = [{ id: null, name: "Sonara", theme: null }, ...items.map((t) => ({ id: t.id, name: t.name, theme: t }))];
  const sonara = { ...SONARA_COLORS[resolvedTheme], ...(accent ? { accent } : {}) };

  return (
    <SettingsSection title="Theme colors" description="Color themes your administrator installed. They follow the dark, light or system choice above.">
      {themes.isPending ? (
        <Skeleton className="h-40" />
      ) : themes.isError ? (
        <ErrorState error={themes.error} title="Couldn’t load the themes" onRetry={() => void themes.refetch()} />
      ) : (
        <>
          {missing && (
            <p className="rounded-xl border border-dashed p-3 text-sm text-muted-foreground" role="status" data-testid="theme-missing">
              The theme you chose isn’t available any more, so Sonara’s own colors are used.
            </p>
          )}
          <div role="radiogroup" aria-label="Theme colors" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3" data-testid="theme-choices">
            {options.map((o, i) => {
              const selected = o.id === current;
              const lacksMode = o.theme ? !o.theme.modes[resolvedTheme] : false;
              return (
                <button
                  key={o.id ?? "sonara"}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  aria-label={o.name}
                  disabled={mutation.isPending}
                  tabIndex={selected || (current === null && i === 0) ? 0 : -1}
                  onClick={() => choose(o.id)}
                  onKeyDown={(e) => {
                    const delta = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
                    if (!delta) return;
                    e.preventDefault();
                    const next = options[(i + delta + options.length) % options.length];
                    choose(next.id);
                    (e.currentTarget.parentElement?.children[(i + delta + options.length) % options.length] as HTMLElement | undefined)?.focus();
                  }}
                  className={cn(
                    "grid min-w-0 content-start gap-2.5 rounded-xl border p-3 text-left outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-ring",
                    selected ? "border-brand bg-brand/5" : "hover:bg-accent/50",
                  )}
                  data-testid="theme-choice"
                  data-theme-id={o.id ?? "sonara"}
                >
                  {o.theme ? <ThemePreview theme={o.theme} mode={resolvedTheme} /> : <ThemeSwatch colors={sonara} radius={10} />}
                  <span className="grid min-w-0 gap-1">
                    <span className="flex min-w-0 items-center gap-2">
                      <span className="min-w-0 truncate text-sm font-medium">{o.name}</span>
                      {selected && <Check className="ml-auto size-4 shrink-0 text-brand-text" aria-hidden />}
                    </span>
                    <span className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                      {o.theme ? (
                        <>
                          {o.theme.official && <ToneBadge tone="good">Official</ToneBadge>}
                          <span>{themeModesLabel(o.theme.modes)}</span>
                          {o.theme.author && <span>· by {o.theme.author}</span>}
                        </>
                      ) : (
                        <span>The built-in colors · dark and light</span>
                      )}
                    </span>
                    {lacksMode && <span className="text-xs text-pretty text-muted-foreground">No {resolvedTheme} colors: Sonara’s are used in {resolvedTheme} mode.</span>}
                    {o.theme?.requires?.some((r) => r.status !== "enabled") && (
                      <span className="text-xs text-pretty text-muted-foreground" data-testid="theme-needs-modules">
                        Uses modules that aren’t enabled here, so those parts keep the built-in look.
                      </span>
                    )}
                  </span>
                </button>
              );
            })}
          </div>
          {items.length === 0 && <p className="text-sm text-muted-foreground">No other themes are installed. Administrators add them in Settings → Themes.</p>}
          {selectedTheme && <ThemeVisualizer nowPlaying={selectedTheme.components?.now_playing} mine />}
          {selectedTheme && <ThemeSuggestions key={selectedTheme.id} theme={selectedTheme} />}
        </>
      )}
    </SettingsSection>
  );
}
