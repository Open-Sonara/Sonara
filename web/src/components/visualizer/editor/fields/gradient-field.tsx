"use client";

/** Sonara Visualizer (Phase 44), editor: a gradient: its stops, each a place and a color, with the gradient drawn above. */
import { Plus, X } from "lucide-react";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { LIMITS } from "@/lib/visualizer/scene/limits";
import type { GradientStop } from "@/lib/visualizer/scene/schema";
import { ColorField, cssOf, type Swatches } from "./color-field";

/** Where a color sits, in percent of the way: typed, or with the arrow keys. */
function StopPlace({ index, at, onChange }: { index: number; at: number; onChange(at: number): void }) {
  const [text, setText] = useState<string | null>(null);
  const shown = String(Math.round(at * 100));
  const commit = (raw: string | null) => {
    setText(null);
    const n = Number((raw ?? "").replace(",", "."));
    if (raw !== null && Number.isFinite(n)) onChange(Math.max(0, Math.min(100, n)) / 100);
  };
  return (
    <div className="relative w-[4.75rem] shrink-0">
      <Input
        className="h-8 pr-6 text-right tabular-nums"
        inputMode="numeric"
        aria-label={`Where color ${index + 1} sits, in percent`}
        value={text ?? shown}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => commit(text)}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit(text);
          if (e.key === "Escape") setText(null);
          if (e.key === "ArrowUp" || e.key === "ArrowDown") {
            e.preventDefault();
            const step = (e.shiftKey ? 10 : 1) * (e.key === "ArrowUp" ? 1 : -1);
            onChange(Math.max(0, Math.min(100, Math.round(at * 100) + step)) / 100);
          }
        }}
      />
      <span aria-hidden className="pointer-events-none absolute top-1/2 right-2 -translate-y-1/2 text-xs text-muted-foreground">
        %
      </span>
    </div>
  );
}

export function gradientCss(stops: readonly GradientStop[], swatches: Swatches): string {
  const sorted = [...stops].sort((a, b) => a.at - b.at);
  if (sorted.length === 1) return cssOf(sorted[0].color, swatches);
  return `linear-gradient(90deg, ${sorted.map((s) => `${cssOf(s.color, swatches)} ${Math.round(s.at * 100)}%`).join(", ")})`;
}

export interface GradientFieldProps {
  label: string;
  value: readonly GradientStop[];
  onChange(value: GradientStop[], final: boolean): void;
  swatches: Swatches;
  help?: string;
  problems?: readonly string[];
}

export function GradientField({ label, value, onChange, swatches, help, problems = [] }: GradientFieldProps) {
  const id = useId();
  const stops = value.length ? value : [{ at: 0, color: "palette:0" }];
  const set = (index: number, stop: Partial<GradientStop>, final = true) => onChange(stops.map((s, i) => (i === index ? { ...s, ...stop } : s)), final);
  const add = () => {
    const sorted = [...stops].sort((a, b) => a.at - b.at);
    // In the widest gap, with the color of its left end.
    let at = 1;
    let color = sorted[sorted.length - 1]?.color ?? "palette:0";
    let gap = -1;
    for (let i = 0; i < sorted.length - 1; i++) {
      const g = sorted[i + 1].at - sorted[i].at;
      if (g > gap) {
        gap = g;
        at = (sorted[i].at + sorted[i + 1].at) / 2;
        color = sorted[i].color;
      }
    }
    onChange([...stops, { at: Math.round(at * 100) / 100, color }], true);
  };
  return (
    <fieldset className="grid gap-2" aria-describedby={help ? `${id}-help` : undefined}>
      <legend className="mb-1.5 text-sm font-medium">{label}</legend>
      <div aria-hidden className="relative h-6 rounded-md border border-border" style={{ background: gradientCss(stops, swatches) }}>
        {stops.map((stop, i) => (
          <span key={i} className="absolute -bottom-1 size-2 -translate-x-1/2 rotate-45 border border-black/60 bg-white" style={{ left: `${stop.at * 100}%` }} />
        ))}
      </div>
      <ol className="grid gap-1.5">
        {stops.map((stop, i) => (
          <li key={i} className="flex items-center gap-1.5">
            <div className="min-w-0 flex-1">
              <ColorField label={`Color ${i + 1}`} value={stop.color} onChange={(color) => set(i, { color })} swatches={swatches} transparent compact />
            </div>
            <StopPlace index={i} at={stop.at} onChange={(at) => set(i, { at })} />
            <Button type="button" variant="ghost" size="icon" className="size-8 shrink-0" disabled={stops.length <= 2} aria-label={`Remove color ${i + 1}`} onClick={() => onChange(stops.filter((_, j) => j !== i), true)}>
              <X className="size-4" aria-hidden />
            </Button>
          </li>
        ))}
      </ol>
      <Button type="button" variant="outline" size="sm" className="justify-self-start" disabled={stops.length >= LIMITS.gradient_stops} onClick={add}>
        <Plus className="size-4" aria-hidden />
        Add a color
      </Button>
      {stops.length >= LIMITS.gradient_stops && <p className="text-[0.8rem] text-muted-foreground">A gradient has at most {LIMITS.gradient_stops} colors.</p>}
      {problems.length > 0 && (
        <p className="text-[0.8rem] text-destructive" role="alert">
          {problems.join(" ")}
        </p>
      )}
      {help && (
        <p id={`${id}-help`} className="text-[0.8rem] text-muted-foreground">
          {help}
        </p>
      )}
    </fieldset>
  );
}
