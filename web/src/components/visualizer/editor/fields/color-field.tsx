"use client";

/**
 * Sonara Visualizer (Phase 44), editor: a color of a preset. Colors of the palette come first (they follow the cover,
 * the theme or the time of day as the palette says), then the background and text colors, then one of the person's own.
 */
import { Check } from "lucide-react";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { COLOR_REF, normalizeHex } from "@/lib/visualizer/scene/color";
import { resolvePalette } from "@/lib/visualizer/scene/palette";
import type { PaletteSpec } from "@/lib/visualizer/scene/types";

export interface Swatches {
  colors: string[];
  background: string;
  text: string;
}

export function swatchesOf(palette: PaletteSpec): Swatches {
  const resolved = resolvePalette(palette);
  return { colors: resolved.colors.slice(0, 6), background: resolved.background, text: resolved.text };
}

/** What a color reference looks like now, for a swatch (CSS). */
export function cssOf(ref: string, swatches: Swatches): string {
  if (ref === "transparent") return "transparent";
  if (ref === "palette:bg") return swatches.background;
  if (ref === "palette:text") return swatches.text;
  if (ref.startsWith("palette:")) {
    const list = swatches.colors;
    return list.length ? list[Number(ref.slice(8)) % list.length] : "#000000";
  }
  return ref;
}

/** Words for a color reference, for its button and screen readers. */
export function colorWords(ref: string): string {
  if (ref === "transparent") return "Transparent";
  if (ref === "palette:bg") return "Background of the palette";
  if (ref === "palette:text") return "Text color of the palette";
  if (ref.startsWith("palette:")) return `Palette color ${Number(ref.slice(8)) + 1}`;
  return ref.toUpperCase();
}

const CHECKER = "repeating-conic-gradient(var(--muted) 0% 25%, transparent 0% 50%) 50% / 10px 10px";

export function Swatch({ color, className }: { color: string; className?: string }) {
  return (
    <span aria-hidden className={cn("inline-block size-5 shrink-0 rounded-sm border border-border", className)} style={{ background: color === "transparent" ? CHECKER : color }} />
  );
}

export interface ColorFieldProps {
  label: string;
  value: string;
  onChange(value: string): void;
  swatches: Swatches;
  help?: string;
  problems?: readonly string[];
  /** Transparent is offered (backgrounds, outlines). */
  transparent?: boolean;
  /** Only colors of one's own (a palette's own colors can't refer to the palette). */
  plain?: boolean;
  disabled?: boolean;
  /** The label only for screen readers (a row that says what it is otherwise, like a gradient's stops). */
  compact?: boolean;
}

export function ColorField({ label, value, onChange, swatches, help, problems = [], transparent = true, plain, disabled, compact }: ColorFieldProps) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [hex, setHex] = useState<string | null>(null);
  const css = cssOf(value, swatches);
  const own = normalizeHex(value);
  const pick = (next: string) => {
    if (COLOR_REF.test(next)) onChange(next);
  };
  const refs = plain ? [] : [...swatches.colors.map((_, i) => `palette:${i}`), "palette:bg", "palette:text"];
  const describedBy = [problems.length ? `${id}-error` : null, help ? `${id}-help` : null].filter(Boolean).join(" ") || undefined;
  const typed = hex ?? (own ? own.slice(0, 7) : "");
  return (
    <div className={cn("grid gap-1.5", compact && "gap-0")}>
      <span id={`${id}-label`} className={compact ? "sr-only" : "text-sm font-medium"}>
        {label}
      </span>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button
            type="button"
            variant="outline"
            className="h-8 w-full justify-start gap-2 px-2 font-normal"
            disabled={disabled}
            aria-labelledby={`${id}-label ${id}-value`}
            aria-describedby={describedBy}
            aria-invalid={problems.length ? true : undefined}
          >
            <Swatch color={css} />
            <span id={`${id}-value`} className="truncate text-sm">
              {colorWords(value)}
            </span>
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-72" align="start" aria-label={label}>
          {refs.length > 0 && (
            <div className="grid gap-2">
              <p className="text-xs font-medium text-muted-foreground">From the palette</p>
              <div className="flex flex-wrap gap-1.5" role="group" aria-label="Colors of the palette">
                {refs.map((ref) => (
                  <button
                    key={ref}
                    type="button"
                    aria-pressed={value === ref}
                    aria-label={colorWords(ref)}
                    title={colorWords(ref)}
                    onClick={() => {
                      pick(ref);
                      setOpen(false);
                    }}
                    className="relative inline-flex size-8 items-center justify-center rounded-md border border-border outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    style={{ background: cssOf(ref, swatches) }}
                  >
                    {value === ref && <Check className="size-4 text-white mix-blend-difference" aria-hidden />}
                  </button>
                ))}
              </div>
              <p className="text-xs text-muted-foreground">These follow the palette: the cover, the theme or the time of day when the palette comes from there.</p>
            </div>
          )}
          <div className={cn("grid gap-2", refs.length > 0 && "mt-3 border-t border-border pt-3")}>
            <label htmlFor={`${id}-hex`} className="text-xs font-medium text-muted-foreground">
              A color of your own
            </label>
            <div className="flex items-center gap-2">
              <input
                type="color"
                aria-label="Choose a color"
                value={own ? own.slice(0, 7) : "#ffffff"}
                onChange={(e) => pick(e.target.value.toLowerCase())}
                className="h-8 w-10 shrink-0 cursor-pointer rounded-md border border-border bg-transparent p-0.5"
              />
              <Input
                id={`${id}-hex`}
                className="h-8 font-mono text-sm"
                value={typed}
                placeholder="#a1b2c3"
                maxLength={9}
                spellCheck={false}
                onChange={(e) => setHex(e.target.value)}
                onBlur={() => {
                  const next = hex === null ? null : normalizeHex(hex.startsWith("#") ? hex : `#${hex}`);
                  setHex(null);
                  if (next) pick(next);
                }}
                onKeyDown={(e) => {
                  if (e.key !== "Enter") return;
                  const next = hex === null ? null : normalizeHex(hex.startsWith("#") ? hex : `#${hex}`);
                  setHex(null);
                  if (next) pick(next);
                }}
              />
            </div>
            {transparent && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="justify-start gap-2"
                aria-pressed={value === "transparent"}
                onClick={() => {
                  pick("transparent");
                  setOpen(false);
                }}
              >
                <Swatch color="transparent" />
                Transparent
              </Button>
            )}
          </div>
        </PopoverContent>
      </Popover>
      {problems.length > 0 && (
        <p id={`${id}-error`} className="text-[0.8rem] text-destructive" role="alert">
          {problems.join(" ")}
        </p>
      )}
      {help && (
        <p id={`${id}-help`} className="text-[0.8rem] text-muted-foreground">
          {help}
        </p>
      )}
    </div>
  );
}
