"use client";

/**
 * Sonara Visualizer (Phase 44), editor: a frequency range, picked on the live spectrum of the preview (drag across it) or
 * from usual ranges; the exact numbers are fields. The spectrum is drawn on the engine's loop through `LiveFeed`, not by
 * React; with reduced motion it is still drawn, as it is what the music does.
 */
import { useEffect, useId, useRef } from "react";
import { cn } from "@/lib/utils";
import type { BandRange } from "@/lib/visualizer/scene/schema";
import { USUAL_RANGES } from "@/lib/visualizer/scene/ranges";
import type { LiveFeed } from "../use-stage";
import { NumberField } from "./number-field";

export const LOW_HZ = 20;
export const HIGH_HZ = 20_000;

/** 0–1 across the picker for a frequency (log scale, as people hear). */
export function xOfHz(hz: number): number {
  return Math.log(Math.max(LOW_HZ, Math.min(HIGH_HZ, hz)) / LOW_HZ) / Math.log(HIGH_HZ / LOW_HZ);
}
export function hzOfX(x: number): number {
  return LOW_HZ * Math.pow(HIGH_HZ / LOW_HZ, Math.max(0, Math.min(1, x)));
}
/** Frequencies people read: 20, 150, 2.4k. */
export function hzWords(hz: number): string {
  return hz >= 1000 ? `${Math.round(hz / 100) / 10} kHz` : `${Math.round(hz)} Hz`;
}

function readVar(element: Element, name: string, fallback: string): string {
  return getComputedStyle(element).getPropertyValue(name).trim() || fallback;
}

export interface BandFieldProps {
  label: string;
  value: BandRange;
  onChange(value: BandRange, final: boolean): void;
  feed: LiveFeed;
  help?: string;
  problems?: readonly string[];
}

export function BandField({ label, value, onChange, feed, help, problems = [] }: BandFieldProps) {
  const id = useId();
  const canvas = useRef<HTMLCanvasElement>(null);
  const band = useRef(value);
  const drag = useRef<number | null>(null);
  useEffect(() => {
    band.current = value;
  });

  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    const ctx = el.getContext("2d");
    if (!ctx) return;
    let colors = { bar: "#888", pick: "#4cc9f0", grid: "#444" };
    const style = () => {
      colors = { bar: readVar(el, "--muted-foreground", "#888"), pick: readVar(el, "--brand", "#4cc9f0"), grid: readVar(el, "--border", "#444") };
    };
    style();
    const theme = new MutationObserver(style);
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ["class", "style", "data-theme"] });
    const draw = (spectrum: Float32Array | null, bins: number, sampleRate: number) => {
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const w = Math.max(1, Math.round(el.clientWidth * dpr));
      const h = Math.max(1, Math.round(el.clientHeight * dpr));
      if (el.width !== w || el.height !== h) {
        el.width = w;
        el.height = h;
      }
      ctx.clearRect(0, 0, w, h);
      const { from, to } = band.current;
      const a = xOfHz(from) * w;
      const b = xOfHz(to) * w;
      ctx.globalAlpha = 0.18;
      ctx.fillStyle = colors.pick;
      ctx.fillRect(a, 0, Math.max(1, b - a), h);
      ctx.globalAlpha = 1;
      ctx.fillStyle = colors.grid;
      for (const hz of [100, 1000, 10_000]) ctx.fillRect(Math.round(xOfHz(hz) * w), 0, 1, h);
      if (spectrum && bins > 0) {
        const columns = Math.min(160, Math.round(w / (3 * dpr)));
        const step = w / columns;
        for (let c = 0; c < columns; c++) {
          const lo = hzOfX(c / columns);
          const hi = hzOfX((c + 1) / columns);
          const binLo = Math.max(1, Math.floor((lo * 2 * bins) / sampleRate));
          const binHi = Math.min(bins - 1, Math.max(binLo, Math.ceil((hi * 2 * bins) / sampleRate)));
          let v = 0;
          for (let i = binLo; i <= binHi; i++) v = Math.max(v, spectrum[i] ?? 0);
          const mid = (lo + hi) / 2;
          ctx.fillStyle = mid >= from && mid <= to ? colors.pick : colors.bar;
          ctx.globalAlpha = mid >= from && mid <= to ? 1 : 0.55;
          const bh = Math.max(dpr, v * h);
          ctx.fillRect(c * step, h - bh, Math.max(1, step - dpr), bh);
        }
        ctx.globalAlpha = 1;
      }
      ctx.fillStyle = colors.pick;
      ctx.fillRect(a, 0, Math.max(1, dpr), h);
      ctx.fillRect(b - dpr, 0, Math.max(1, dpr), h);
    };
    draw(null, 0, 48_000);
    const stop = feed.listen((frame) => draw(frame.hasSpectrum ? frame.spectrum : null, frame.bins, frame.sampleRate), { spectrum: true });
    return () => {
      stop();
      theme.disconnect();
    };
  }, [feed]);

  const at = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    return hzOfX((e.clientX - rect.left) / Math.max(1, rect.width));
  };
  const range = (a: number, b: number): BandRange => {
    const lo = Math.round(Math.min(a, b));
    const hi = Math.round(Math.max(a, b, lo + 1));
    return { from: Math.max(LOW_HZ, lo), to: Math.min(HIGH_HZ, hi) };
  };

  const chosen = (r: BandRange) => Math.abs(r.from - value.from) < 1 && Math.abs(r.to - value.to) < 1;
  return (
    <fieldset className="grid gap-2" aria-describedby={help ? `${id}-help` : undefined}>
      <legend className="mb-1.5 text-sm font-medium">{label}</legend>
      <div className="relative">
        <canvas
          ref={canvas}
          aria-hidden
          className="h-20 w-full cursor-crosshair touch-none rounded-md border border-border bg-muted/40"
          onPointerDown={(e) => {
            e.currentTarget.setPointerCapture(e.pointerId);
            drag.current = at(e);
          }}
          onPointerMove={(e) => {
            if (drag.current === null) return;
            onChange(range(drag.current, at(e)), false);
          }}
          onPointerUp={(e) => {
            if (drag.current === null) return;
            const next = range(drag.current, at(e));
            drag.current = null;
            if (next.to - next.from > 2) onChange(next, true);
          }}
          onPointerCancel={() => {
            drag.current = null;
          }}
        />
        <div aria-hidden className="pointer-events-none mt-0.5 flex justify-between text-[0.7rem] text-muted-foreground">
          <span>20 Hz</span>
          <span>100 Hz</span>
          <span>1 kHz</span>
          <span>10 kHz</span>
          <span>20 kHz</span>
        </div>
      </div>
      <p className="text-xs text-muted-foreground">
        {hzWords(value.from)} to {hzWords(value.to)}. Drag across the spectrum, or pick a range:
      </p>
      <div className="flex flex-wrap gap-1.5" role="group" aria-label={`Usual ranges for ${label}`}>
        {USUAL_RANGES.map((r) => (
          <button
            key={r.label}
            type="button"
            aria-pressed={chosen(r.band)}
            onClick={() => onChange({ ...r.band }, true)}
            className={cn(
              "rounded-full border border-border px-2.5 py-1 text-xs outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring",
              chosen(r.band) && "border-brand bg-brand/10 text-foreground",
            )}
          >
            {r.label}
          </button>
        ))}
      </div>
      <div className="grid grid-cols-2 gap-3">
        <NumberField spec={{ label: "From", min: LOW_HZ, max: HIGH_HZ, step: 1, unit: "Hz", type: "integer" }} value={value.from} label={`${label}: from`} onChange={(from, final) => onChange(range(from, Math.max(from + 1, value.to)), final)} slider={false} />
        <NumberField spec={{ label: "To", min: LOW_HZ, max: HIGH_HZ, step: 1, unit: "Hz", type: "integer" }} value={value.to} label={`${label}: to`} onChange={(to, final) => onChange(range(Math.min(value.from, to - 1), to), final)} slider={false} />
      </div>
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
