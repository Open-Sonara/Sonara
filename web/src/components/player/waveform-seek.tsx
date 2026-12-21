"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Slider as SliderPrimitive } from "radix-ui";
import type { MarkerSet, SeekBarStyle, ThemeComponents } from "@/lib/api/types";
import { describePosition, markerTolerance, nearestMarker, percentOf } from "@/lib/player/markers";
import { barHeight, downsample, isPlayed } from "@/lib/player/waveform";
import { cn } from "@/lib/utils";

// The drawn styles fill an h-8 (32 px) slider, so circles stay round.
const DRAWN_HEIGHT = 32;
const TONES: Record<string, string> = { neutral: "var(--muted-foreground)", good: "var(--success)", warning: "var(--warning)", bad: "var(--destructive)" };
const TEST_IDS: Record<SeekBarStyle, string> = {
  plain: "plain-seek",
  thin: "thin-seek",
  waveform: "waveform-seek",
  mirrored: "mirrored-seek",
  dots: "dots-seek",
  module: "module-seek",
};

/**
 * How many bars fit `width` with `gap` px between them (at least `minBar` px per bar: 2 for bars, 5 for dots), up to
 * `wanted` and what's there.
 */
export function barCount(width: number, gap: number, wanted: number, available: number, minBar = 2): number {
  const most = Math.min(wanted, available);
  if (!Number.isFinite(width) || width <= 0) return Math.max(0, Math.min(most, 80));
  return Math.max(Math.min(8, most), Math.min(most, Math.floor(width / (gap + minBar))));
}

const minBarFor = (style: string) => (style === "dots" ? 5 : 2);

/**
 * The track's loudness drawn as bars from a baseline, mirrored around a center line, or as dots. `covered` below 1: the
 * bars show the beginning of a long song; the rest is a plain line, because nobody knows how loud it is.
 */
function DrawnTrack({ style, bars, covered, seek, width, value, max }: { style: "waveform" | "mirrored" | "dots"; bars: number[]; covered: number; seek: ThemeComponents["seek_bar"]; width: number; value: number; max: number }) {
  const count = barCount(width * covered, seek.gap, seek.bars, bars.length, minBarFor(style));
  const shown = useMemo(() => downsample(bars, count), [bars, count]);
  const w = width > 0 ? width : (shown.length * 4) / covered;
  const end = w * covered;
  const slot = shown.length > 0 ? end / shown.length : 4;
  const barWidth = Math.max(1, slot - seek.gap);
  const H = DRAWN_HEIGHT;
  const played: ReactNode[] = [];
  const rest: ReactNode[] = [];
  shown.forEach((bar, i) => {
    const x = i * slot + (slot - barWidth) / 2;
    const into = isPlayed(i, shown.length, value, max * covered) ? played : rest;
    if (style === "dots") {
      // A row of dots whose size follows the loudness (never smaller than a visible speck).
      const r = Math.max(1.25, Math.min(barWidth / 2, H / 2) * (0.35 + 0.65 * (bar / 255)));
      into.push(<circle key={i} cx={x + barWidth / 2} cy={H / 2} r={r} />);
      return;
    }
    const rx = seek.rounded ? Math.min(barWidth / 2, 2) : 0;
    if (style === "waveform") {
      const h = barHeight(bar, H);
      into.push(<rect key={i} x={x} y={H - h} width={barWidth} height={h} rx={rx} />);
      return;
    }
    // mirrored: the bar above the center line, its reflection (fainter) below
    const half = barHeight(bar, H / 2 - 1);
    into.push(
      <g key={i}>
        <rect x={x} y={H / 2 - 1 - half} width={barWidth} height={half} rx={rx} />
        <rect x={x} y={H / 2 + 1} width={barWidth} height={half * 0.8} rx={rx} opacity={0.55} />
      </g>,
    );
  });
  if (covered < 1) {
    const from = end + seek.gap;
    const at = Math.max(from, w * Math.min(1, max > 0 ? value / max : 0));
    const y = style === "waveform" ? H - 2 : H / 2 - 1;
    if (at > from) played.push(<rect key="line" x={from} y={y} width={at - from} height={2} />);
    rest.push(<rect key="line" x={at} y={y} width={Math.max(0, w - at)} height={2} data-testid="seek-unknown" />);
  }
  return (
    <svg viewBox={`0 0 ${w} ${H}`} preserveAspectRatio="none" className="size-full overflow-visible" aria-hidden focusable="false">
      {style === "mirrored" && <rect x={0} y={H / 2 - 0.5} width={w} height={1} style={{ fill: "var(--waveform-rest)" }} />}
      <g style={{ fill: "var(--waveform-rest)" }}>{rest}</g>
      <g style={{ fill: "var(--waveform-played)" }} data-seek-played>
        {played}
      </g>
    </svg>
  );
}

/** Ticks and shaded ranges from modules, drawn over any seek bar style (they never take the pointer). */
function MarkerLayer({ markers, durationMs, labelAt }: { markers: MarkerSet; durationMs: number; labelAt: number | null }) {
  const label = labelAt === null ? null : nearestMarker(labelAt, markers, markerTolerance(durationMs));
  return (
    <div aria-hidden className="pointer-events-none absolute inset-0 z-[1]" data-testid="seek-markers">
      {markers.ranges.map((r, i) => (
        <span
          key={`r${i}`}
          className="absolute inset-y-0 rounded-sm"
          style={{ left: `${percentOf(r.start_ms, durationMs)}%`, width: `${percentOf(r.end_ms, durationMs) - percentOf(r.start_ms, durationMs)}%`, background: `color-mix(in oklab, ${TONES[r.tone] ?? TONES.neutral} 24%, transparent)` }}
          title={r.label}
          data-testid="seek-range"
          data-tone={r.tone}
        />
      ))}
      {markers.markers.map((m, i) => (
        <span
          key={`m${i}`}
          className={cn("absolute inset-y-0.5 w-0.5 -translate-x-1/2 rounded-full", m.kind === "highlight" ? "bg-brand" : "bg-foreground/70")}
          style={{ left: `${percentOf(m.position_ms, durationMs)}%` }}
          data-testid="seek-marker"
          data-kind={m.kind}
        />
      ))}
      {label && (
        <span
          className="absolute bottom-full mb-1.5 -translate-x-1/2 whitespace-nowrap rounded-md border bg-popover px-2 py-0.5 text-xs text-popover-foreground shadow-md"
          style={{ left: `${percentOf(label.position_ms, durationMs)}%` }}
          data-testid="seek-marker-label"
        >
          {label.label}
        </span>
      )}
    </div>
  );
}

/**
 * The seek bar in every style a theme or a person can choose: plain, thin, the waveform (from a baseline), mirrored,
 * dots, or a module's component (drawn in a frame underneath). It is always the same Radix slider (arrow keys, Page
 * Up/Down, Home/End, aria-valuetext with times and any marker or range the position is at); only the drawing
 * changes. Module markers sit in an overlay on top of every style.
 */
export function SeekSlider({
  style,
  seek,
  bars,
  covered = 1,
  value,
  max,
  disabled,
  valueText,
  describedBy,
  onValueChange,
  onValueCommit,
  markers,
  frame,
  onPointer,
  className,
}: {
  style: SeekBarStyle;
  seek: ThemeComponents["seek_bar"];
  bars: number[] | null;
  /** The part of the song (0–1) the bars show, from its beginning. */
  covered?: number;
  /** Seconds. */
  value: number;
  max: number;
  disabled: boolean;
  valueText: string;
  describedBy?: string;
  onValueChange: (value: number) => void;
  onValueCommit: (value: number) => void;
  markers?: MarkerSet | null;
  /** The module's component (style "module"), drawn under the slider. */
  frame?: ReactNode;
  /** Where the pointer is over the bar (ms), or null when it leaves. */
  onPointer?: (ms: number | null) => void;
  className?: string;
}) {
  const root = useRef<HTMLSpanElement>(null);
  const [width, setWidth] = useState(0);
  const [hoverMs, setHoverMs] = useState<number | null>(null);
  const [focused, setFocused] = useState(false);
  useEffect(() => {
    const el = root.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const durationMs = max * 1000;
  const hasMarkers = Boolean(markers && (markers.markers.length > 0 || markers.ranges.length > 0));
  const where = hasMarkers ? describePosition(value * 1000, durationMs, markers) : "";
  const text = where ? `${valueText}, ${where}` : valueText;
  const drawn = (style === "waveform" || style === "mirrored" || style === "dots") && bars && bars.length > 0;
  const tall = drawn || style === "module";
  const pointerAt = (clientX: number) => {
    const el = root.current;
    if (!el || !(max > 0)) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0) return null;
    return Math.min(1, Math.max(0, (clientX - rect.left) / rect.width)) * durationMs;
  };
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
      onPointerMove={(e) => {
        const ms = pointerAt(e.clientX);
        setHoverMs(ms);
        onPointer?.(ms);
      }}
      onPointerLeave={() => {
        setHoverMs(null);
        onPointer?.(null);
      }}
      className={cn(
        "group/seek relative flex w-full cursor-pointer touch-none items-center select-none data-disabled:cursor-default data-disabled:opacity-50",
        // A finger needs more than the line's height to land on (the line stays the same).
        tall ? "h-8" : style === "thin" ? "h-3 pointer-coarse:h-8" : "h-4 pointer-coarse:h-8",
        className,
      )}
      data-testid={TEST_IDS[drawn || style === "module" || style === "plain" || style === "thin" ? style : "plain"]}
      data-seek-style={style}
      data-bars={drawn ? barCount(width * covered, seek.gap, seek.bars, bars!.length, minBarFor(style)) : undefined}
    >
      {style === "module" && frame && <div className="pointer-events-none absolute inset-0">{frame}</div>}
      {drawn ? (
        <SliderPrimitive.Track className="absolute inset-0 bg-transparent">
          <DrawnTrack style={style as "waveform" | "mirrored" | "dots"} bars={bars!} covered={covered} seek={seek} width={width} value={value} max={max} />
        </SliderPrimitive.Track>
      ) : style === "module" ? (
        <SliderPrimitive.Track className="absolute inset-0 bg-transparent" />
      ) : (
        // The line: the text color on a muted track; the accent while it's hovered or focused.
        <SliderPrimitive.Track className={cn("relative grow overflow-hidden rounded-full bg-[var(--seek-rest)]", style === "thin" ? "h-0.5" : "h-1")}>
          <SliderPrimitive.Range
            className="absolute h-full rounded-full bg-[var(--seek-played)] group-hover/seek:bg-brand group-has-[:focus-visible]/seek:bg-brand group-data-disabled/seek:bg-[var(--seek-played)]"
            data-seek-played
          />
        </SliderPrimitive.Track>
      )}
      {hasMarkers && <MarkerLayer markers={markers!} durationMs={durationMs} labelAt={hoverMs ?? (focused ? value * 1000 : null)} />}
      <SliderPrimitive.Thumb
        aria-label="Seek"
        aria-valuetext={text}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        className={cn(
          "relative z-[2] block shrink-0 outline-none ring-ring/50 focus-visible:ring-3",
          drawn || style === "module"
            ? "h-6 w-1 rounded-full bg-foreground opacity-0 shadow-sm transition-opacity group-hover/seek:opacity-100 focus-visible:opacity-100 pointer-coarse:opacity-100 motion-reduce:transition-none"
            : style === "thin"
              ? "size-2.5 rounded-full bg-foreground opacity-0 shadow-sm transition-opacity group-hover/seek:opacity-100 focus-visible:opacity-100 pointer-coarse:opacity-100 motion-reduce:transition-none after:absolute after:-inset-2"
              : // No thumb at rest; a small round one on hover or keyboard focus (always with touch: there's no hover).
                "size-3 rounded-full bg-foreground opacity-0 shadow-sm transition-opacity group-hover/seek:opacity-100 focus-visible:opacity-100 pointer-coarse:opacity-100 motion-reduce:transition-none after:absolute after:-inset-2",
        )}
      />
    </SliderPrimitive.Root>
  );
}
