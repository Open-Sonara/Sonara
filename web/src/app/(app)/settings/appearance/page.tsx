"use client";

import { Check, Monitor, Moon, Sun } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { SettingsSection } from "@/components/settings/settings-section";
import { useSavePreferences } from "@/components/settings/use-preferences";
import { useTheme } from "@/components/layout/theme-provider";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Slider } from "@/components/ui/slider";
import type { ThemeMode } from "@/lib/api/types";
import { ACCENT_PRESETS, DEFAULT_ACCENT, isHexColor } from "@/lib/theme/color";
import { accentCheck, readableShade, SONARA_COLORS } from "@/lib/theme/themes";
import { useActiveTheme, useAppearance } from "@/components/layout/theme-bridge";
import { ThemesSection } from "@/components/settings/theme-chooser";
import { SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { withOverrides } from "@/lib/theme/components";
import { CustomizeSection } from "@/components/settings/customize-appearance";
import { validateHexColor } from "@/lib/utils/validation";
import { cn } from "@/lib/utils";
import { ModuleThemesSection } from "@/components/modules/module-themes";

const THEMES: { value: ThemeMode; label: string; icon: typeof Moon; description: string }[] = [
  { value: "dark", label: "Dark", icon: Moon, description: "Low-glare ink, the default" },
  { value: "light", label: "Light", icon: Sun, description: "Bright surfaces for daylight" },
  { value: "system", label: "System", icon: Monitor, description: "Follow your device setting" },
];

function ThemePicker() {
  const { theme, setTheme } = useTheme();
  const { preferences, save, mutation } = useSavePreferences();

  const choose = async (value: ThemeMode) => {
    if (value === theme) return;
    const previous = preferences?.theme ?? theme;
    setTheme(value);
    const ok = await save({ theme: value });
    if (!ok) setTheme(previous);
  };

  return (
    <SettingsSection title="Theme" description="Applies immediately on this device and is saved to your account.">
      <div role="radiogroup" aria-label="Theme" className="grid gap-3 sm:grid-cols-3" data-arrow-nav>
        {THEMES.map(({ value, label, icon: Icon, description }) => {
          const selected = theme === value;
          return (
            <button
              key={value}
              type="button"
              role="radio"
              aria-checked={selected}
              disabled={mutation.isPending}
              onClick={() => void choose(value)}
              onKeyDown={(e) => {
                const i = THEMES.findIndex((t) => t.value === value);
                if (e.key === "ArrowRight" || e.key === "ArrowDown") {
                  e.preventDefault();
                  void choose(THEMES[(i + 1) % THEMES.length].value);
                } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
                  e.preventDefault();
                  void choose(THEMES[(i - 1 + THEMES.length) % THEMES.length].value);
                }
              }}
              tabIndex={selected ? 0 : -1}
              className={cn(
                "grid gap-3 rounded-xl border p-3 text-left outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-ring",
                selected ? "border-brand bg-brand/5" : "hover:bg-accent/50",
              )}
            >
              <div
                aria-hidden
                className={cn(
                  "flex h-16 overflow-hidden rounded-lg border",
                  value === "light" ? "bg-[#f6f7f9]" : value === "dark" ? "bg-[#0b0d10]" : "bg-[linear-gradient(90deg,#0b0d10_50%,#f6f7f9_50%)]",
                )}
              >
                <div className={cn("w-1/3 border-r", value === "light" ? "border-[#dde1e7] bg-[#eff1f4]" : "border-[#1c2128] bg-[#0e1014]")} />
                <div className="flex flex-1 flex-col justify-end gap-1 p-2">
                  <div className="h-1.5 w-2/3 rounded-full bg-brand" />
                  <div className={cn("h-1.5 w-1/2 rounded-full", value === "light" ? "bg-[#d3d8df]" : "bg-[#2a3039]")} />
                </div>
              </div>
              <div className="flex items-start justify-between gap-2">
                <span className="grid gap-0.5">
                  <span className="flex items-center gap-1.5 text-sm font-medium">
                    <Icon className="size-4" aria-hidden /> {label}
                  </span>
                  <span className="text-xs text-muted-foreground">{description}</span>
                </span>
                {selected && <Check className="size-4 text-brand-text" aria-hidden />}
              </div>
            </button>
          );
        })}
      </div>
    </SettingsSection>
  );
}

/**
 * "Waveform progress bar" (Phase 25), now the seek bar override: on is the waveform (or the theme's own waveform-style
 * bar), off the line. Sonara's own bar is the line, so this is off unless you or the theme chose a waveform.
 */
function PlayerAppearance() {
  const { preferences, save, mutation } = useSavePreferences();
  const { base, components } = useAppearance();
  const flat = (style: string) => style === "plain" || style === "thin";
  const on = !flat(components.seek_bar.style);
  const toggle = (v: boolean) => {
    if (!preferences) return;
    const prefs = preferences.preferences ?? {};
    // Only a real choice is stored: back to "Theme default" whenever the theme's own bar already looks that way.
    const style = v ? (flat(base.seek_bar.style) ? "waveform" : undefined) : flat(base.seek_bar.style) ? undefined : "plain";
    void save({ preferences: withOverrides(prefs, "seek_bar", { style, component: undefined }) });
  };
  return (
    <SettingsSection title="Player">
      <SwitchRow
        className="pt-0"
        title="Waveform progress bar"
        description="Draws the seek bar as the track’s loudness, played part in your accent colour. Tracks that haven’t been analyzed yet keep the plain bar. More seek bar styles are under Customize."
        control={(p) => <Switch {...p} checked={on} disabled={mutation.isPending || !preferences} onCheckedChange={toggle} />}
      />
    </SettingsSection>
  );
}

function AccentPicker() {
  const { accent, setAccent, resolvedTheme } = useTheme();
  const { theme: activeTheme } = useActiveTheme();
  const themeColors = activeTheme?.modes[resolvedTheme] ?? null;
  const { preferences, save, mutation } = useSavePreferences();
  const current = accent ?? DEFAULT_ACCENT;
  const presetMatch = ACCENT_PRESETS.find((p) => p.hex.toLowerCase() === current.toLowerCase());
  const [custom, setCustom] = useState(presetMatch ? "" : current);
  const [customError, setCustomError] = useState<string | null>(null);

  // Leaving the page drops an un-applied preview and restores the saved accent.
  const saved = useRef<string | null>(preferences?.accent_color ?? null);
  useEffect(() => {
    saved.current = preferences?.accent_color ?? null;
  }, [preferences?.accent_color]);
  useEffect(() => () => setAccent(saved.current), [setAccent]);

  const commit = async (value: string | null) => {
    const previous = preferences?.accent_color ?? null;
    setAccent(value);
    const ok = await save({ accent_color: value });
    if (!ok) setAccent(previous);
  };

  // Checked against the background you actually see: the theme's, or Sonara's own for this mode.
  const background = themeColors?.background ?? SONARA_COLORS[resolvedTheme].background;
  const candidate = isHexColor(custom) ? custom : current;
  const check = accentCheck(candidate, background);
  const shade = check.level === "warn" ? readableShade(candidate, background, resolvedTheme) : null;
  const refusal = (ratio: number) => `This colour is only ${ratio}:1 against the ${themeColors ? `${activeTheme?.name} ` : ""}${resolvedTheme} background. Accents need at least 3:1 to be seen; choose a stronger colour.`;
  const setAside = Boolean(themeColors && accent && accentCheck(accent, themeColors.background).level === "refuse");

  return (
    <SettingsSection
      title="Accent colour"
      description="Used for highlights, the active navigation item and primary buttons. Album artwork may tint the now-playing view in later phases."
    >
      <div role="radiogroup" aria-label="Accent presets" className="flex flex-wrap gap-3">
        {ACCENT_PRESETS.map((preset) => {
          const selected = presetMatch?.id === preset.id;
          return (
            <button
              key={preset.id}
              type="button"
              role="radio"
              aria-checked={selected}
              aria-label={preset.id === "ember" ? `${preset.label} (default)` : preset.label}
              disabled={mutation.isPending}
              onClick={() => {
                setCustom("");
                setCustomError(null);
                void commit(preset.hex === DEFAULT_ACCENT ? null : preset.hex);
              }}
              className="group grid justify-items-center gap-1.5 rounded-lg p-1 outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <span
                className={cn(
                  "grid size-9 place-items-center rounded-full ring-2 ring-offset-2 ring-offset-card transition-shadow duration-150",
                  selected ? "ring-foreground" : "ring-transparent group-hover:ring-border",
                )}
                style={{ backgroundColor: preset.hex }}
              >
                {selected && <Check className="size-4 text-[#0b0d10]" strokeWidth={3} aria-hidden />}
              </span>
              <span className="text-xs text-muted-foreground">{preset.label}</span>
            </button>
          );
        })}
      </div>

      <div className="grid gap-2">
        <Label htmlFor="custom-accent">Custom colour</Label>
        <div className="flex flex-wrap items-start gap-2">
          <input
            type="color"
            aria-label="Pick a custom colour"
            value={isHexColor(custom) ? custom : current}
            onChange={(e) => {
              setCustom(e.target.value);
              setCustomError(null);
              setAccent(e.target.value, { persist: false });
            }}
            className="h-9 w-12 cursor-pointer rounded-lg border bg-transparent p-1"
          />
          <Input
            id="custom-accent"
            className="w-36 font-mono"
            placeholder="#rrggbb"
            value={custom}
            spellCheck={false}
            aria-invalid={customError ? true : undefined}
            aria-describedby={customError ? "custom-accent-error" : undefined}
            onChange={(e) => {
              const value = e.target.value.trim();
              setCustom(value);
              setCustomError(null);
              if (isHexColor(value)) setAccent(value, { persist: false });
            }}
          />
          <Button
            type="button"
            variant="outline"
            disabled={mutation.isPending || !custom}
            onClick={() => {
              const error = validateHexColor(custom) ?? (accentCheck(custom, background).level === "refuse" ? refusal(accentCheck(custom, background).ratio) : null);
              setCustomError(error);
              if (!error) void commit(custom.toLowerCase());
            }}
          >
            Apply
          </Button>
        </div>
        {customError && (
          <p id="custom-accent-error" role="alert" className="text-[0.8rem] text-destructive">
            {customError}
          </p>
        )}
        {!customError && isHexColor(custom) && check.level === "refuse" && (
          <p className="text-[0.8rem] text-destructive" role="status" data-testid="accent-refused">
            {refusal(check.ratio)}
          </p>
        )}
        {check.level === "warn" && (
          <div className="grid gap-2 rounded-lg border border-warning/40 bg-warning/10 p-3 text-[0.8rem]" role="status" data-testid="accent-warning">
            <p className="text-pretty">
              {candidate} is {check.ratio}:1 against the {resolvedTheme} background: fine for buttons and outlines, but accent-colored text will be hard to read (it needs 4.5:1).
            </p>
            {shade && (
              <div className="flex flex-wrap items-center gap-2">
                <span className="size-5 rounded-full border" style={{ backgroundColor: shade }} aria-hidden />
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={mutation.isPending}
                  onClick={() => {
                    setCustom(shade);
                    setCustomError(null);
                    void commit(shade);
                  }}
                >
                  Use the readable shade {shade}
                </Button>
              </div>
            )}
          </div>
        )}
        {setAside && (
          <p className="text-[0.8rem] text-muted-foreground text-pretty" data-testid="accent-set-aside">
            Your accent isn’t readable on {activeTheme?.name}’s background, so the theme’s own accent is used while it’s on.
          </p>
        )}
      </div>

      <div className="grid gap-3 rounded-xl border bg-background/40 p-4" aria-label="Preview">
        <span className="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">Preview</span>
        <div className="flex flex-wrap items-center gap-3">
          <Button type="button" tabIndex={-1}>
            Primary action
          </Button>
          <span className="text-sm font-medium text-brand-text">Highlighted text</span>
          <Slider className="w-40" defaultValue={[60]} max={100} aria-hidden tabIndex={-1} />
        </div>
      </div>
    </SettingsSection>
  );
}

export default function AppearanceSettingsPage() {
  return (
    <div className="grid gap-6">
      <ThemePicker />
      <ThemesSection />
      <AccentPicker />
      <PlayerAppearance />
      <CustomizeSection />
      <ModuleThemesSection />
    </div>
  );
}
