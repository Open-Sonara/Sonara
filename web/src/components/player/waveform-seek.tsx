"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { Slider as SliderPrimitive } from "radix-ui";
import { barHeight, barsForWidth, downsample, isPlayed } from "@/lib/player/waveform";
import { cn } from "@/lib/utils";

const HEIGHT = 28;

/**
 * The seek bar drawn as the track's loudness: played bars in the accent color, the rest muted. It is the same Radix
 * slider as the plain bar (arrow keys, Page Up/Down, Home/End, and aria-valuetext with times), only drawn differently.
 */
export function WaveformSlider({
  bars,
  value,
  max,
  disabled,
  valueText,
  describedBy,
  onValueChange,
  onValueCommit,
  className,
}: {
  bars: number[];
  value: number;
  max: number;
  disabled: boolean;
  valueText: string;
  describedBy?: string;
  onValueChange: (value: number) => void;
  onValueCommit: (value: number) => void;
  className?: string;
}) {
  const root = useRef<HTMLSpanElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = root.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const count = barsForWidth(width, bars.length);
  const shown = useMemo(() => downsample(bars, count), [bars, count]);
  return (
    <SliderPrimitive.Root
      ref={root}
      min={0}
      max={max > 0 ? max : 1}
      step={1}
      value={[value]}
      disabled={disabled}
      onValueChange={([v]) => onValueChange(v)}
      onValueCommit={([v]) => onValueCommit(v)}
      aria-describedby={describedBy}
      className={cn("group/wave relative flex h-8 w-full cursor-pointer touch-none items-center select-none data-disabled:cursor-default data-disabled:opacity-50", className)}
      data-testid="waveform-seek"
      data-bars={shown.length}
    >
      <SliderPrimitive.Track className="absolute inset-0 bg-transparent">
        <svg viewBox={`0 0 ${shown.length * 4} ${HEIGHT + 4}`} preserveAspectRatio="none" className="size-full" aria-hidden focusable="false">
          {shown.map((bar, i) => {
            const h = barHeight(bar, HEIGHT);
            return (
              <rect
                key={i}
                x={i * 4 + 0.5}
                y={(HEIGHT + 4 - h) / 2}
                width={3}
                height={h}
                rx={1}
                className={isPlayed(i, shown.length, value, max) ? "fill-brand" : "fill-muted-foreground/35"}
              />
            );
          })}
        </svg>
      </SliderPrimitive.Track>
      <SliderPrimitive.Thumb
        aria-label="Seek"
        aria-valuetext={valueText}
        className="block h-6 w-1 rounded-full bg-foreground opacity-0 shadow-sm ring-ring/50 transition-opacity outline-none group-hover/wave:opacity-100 focus-visible:opacity-100 focus-visible:ring-3 motion-reduce:transition-none"
      />
    </SliderPrimitive.Root>
  );
}
