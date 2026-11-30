"use client";

import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import type { EqBand, EqChain } from "@/lib/api/types";
import { FREQ_MAX_HZ, FREQ_MIN_HZ, GAIN_LIMIT_DB, GRAPHIC_RANGE_DB, Q_MAX, Q_MIN, bandTypeLabel, formatDb, formatFreq, hasGain, hasQ, responseCurve } from "@/lib/player/eq";
import { readSpectrum, spectrumSupport } from "@/lib/player/spectrum";
import { cn } from "@/lib/utils";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { usePlayerStore } from "@/stores/player-store";

const clamp = (v: number, min: number, max: number) => Math.min(max, Math.max(min, v));
const round = (v: number, digits: number) => Math.round(v * 10 ** digits) / 10 ** digits;
const HEIGHT = 216;
const PAD = { l: 38, r: 12, t: 12, b: 24 };
const FREQ_TICKS = [50, 100, 200, 500, 1000, 2000, 5000, 10000];
/** On a narrow curve only these frequencies get a label (the grid lines stay). */
const MAIN_TICKS = new Set([100, 1000, 10000]);
const SPECTRUM_MIN_HZ = 30;
const SPECTRUM_MAX_HZ = 16_000;

/** Frequencies are drawn on a log scale; dB linearly. */
export function curveScale(width: number, yMax: number) {
  const plotW = Math.max(40, width - PAD.l - PAD.r);
  const plotH = HEIGHT - PAD.t - PAD.b;
  const span = Math.log(FREQ_MAX_HZ / FREQ_MIN_HZ);
  return {
    plotW,
    plotH,
    x: (freq: number) => PAD.l + (Math.log(clamp(freq, FREQ_MIN_HZ, FREQ_MAX_HZ) / FREQ_MIN_HZ) / span) * plotW,
    freqAt: (px: number) => clamp(FREQ_MIN_HZ * Math.exp(((px - PAD.l) / plotW) * span), FREQ_MIN_HZ, FREQ_MAX_HZ),
    y: (db: number) => PAD.t + ((yMax - clamp(db, -yMax, yMax)) / (2 * yMax)) * plotH,
    dbAt: (py: number) => yMax - ((py - PAD.t) / plotH) * 2 * yMax,
  };
}

/** A frequency rounded as people read it: 1 Hz below 1 kHz, 10 Hz above. */
export function roundFreq(freq: number): number {
  return freq < 1000 ? Math.round(freq) : Math.round(freq / 10) * 10;
}

export function describeBand(band: EqBand, index: number): string {
  const parts = [`Band ${index + 1}: ${bandTypeLabel(band.type)}`, formatFreq(band.freq)];
  if (hasGain(band.type)) parts.push(formatDb(band.gain));
  if (hasQ(band.type)) parts.push(`Q ${round(band.q, 2)}`);
  if (!band.enabled) parts.push("off");
  return parts.join(", ");
}

/**
 * The equalizer's frequency response, drawn from the same biquad math the engine plays, with a node per band:
 * drag it (frequency and gain; the graphic view keeps frequencies fixed), scroll over it for Q, or focus it and use
 * the keyboard. Behind the curve, the music's spectrum while it plays (not with reduced motion).
 */
export function ResponseCurve({
  chain,
  under,
  sampleRate,
  view,
  selected,
  onSelect,
  onBandChange,
  disabled,
  label,
}: {
  chain: EqChain;
  /** The default EQ under a song's EQ added on top: the combined curve is drawn too. */
  under?: EqChain | null;
  sampleRate: number;
  view: "graphic" | "parametric";
  selected: number | null;
  onSelect: (index: number) => void;
  onBandChange: (index: number, band: EqBand) => void;
  disabled?: boolean;
  label: string;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [width, setWidth] = useState(640);
  const [focused, setFocused] = useState<number | null>(null);
  const drag = useRef<{ index: number; pointer: number } | null>(null);
  const hintId = useId();
  const reducedMotion = useMediaQuery("(prefers-reduced-motion: reduce)");
  const playing = usePlayerStore((s) => s.isPlaying);
  const graphic = view === "graphic";
  const yMax = graphic ? 18 : GAIN_LIMIT_DB;
  const gainLimit = graphic ? GRAPHIC_RANGE_DB : GAIN_LIMIT_DB;
  const scale = useMemo(() => curveScale(width, yMax), [width, yMax]);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const measure = () => setWidth(Math.max(240, Math.round(el.clientWidth)));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // Curves without the preamps, so the nodes sit on them; the preamp and the peak are shown below the curve.
  const points = Math.max(60, Math.round(scale.plotW / 3));
  const own = useMemo(() => responseCurve([{ bands: chain.bands, preamp_db: 0 }], sampleRate, points), [chain.bands, sampleRate, points]);
  const total = useMemo(
    () => (under ? responseCurve([{ bands: under.bands, preamp_db: 0 }, { bands: chain.bands, preamp_db: 0 }], sampleRate, points) : null),
    [under, chain.bands, sampleRate, points],
  );
  const path = (pts: { freq: number; db: number }[]) => pts.map((p, i) => `${i ? "L" : "M"}${scale.x(p.freq).toFixed(1)},${scale.y(p.db).toFixed(1)}`).join("");
  const zeroY = scale.y(0);
  const area = `${path(own)}L${scale.x(FREQ_MAX_HZ).toFixed(1)},${zeroY.toFixed(1)}L${scale.x(FREQ_MIN_HZ).toFixed(1)},${zeroY.toFixed(1)}Z`;

  // Live spectrum: only while music plays, Web Audio's analyser is running and motion is welcome.
  const spectrumOn = playing && !reducedMotion && spectrumSupport().state === "ready";
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!spectrumOn || !canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(HEIGHT * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    const color = getComputedStyle(canvas).color;
    let frame = 0;
    let last = 0;
    const draw = (now: number) => {
      frame = requestAnimationFrame(draw);
      if (now - last < 33 || document.hidden) return;
      last = now;
      const bands = readSpectrum();
      ctx.clearRect(0, 0, width, HEIGHT);
      if (!bands) return;
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.16;
      const n = bands.length;
      const bottom = PAD.t + scale.plotH;
      for (let i = 0; i < n; i += 1) {
        const from = scale.x(SPECTRUM_MIN_HZ * (SPECTRUM_MAX_HZ / SPECTRUM_MIN_HZ) ** (i / n));
        const to = scale.x(SPECTRUM_MIN_HZ * (SPECTRUM_MAX_HZ / SPECTRUM_MIN_HZ) ** ((i + 1) / n));
        const h = (bands[i] / 255) * scale.plotH * 0.92;
        ctx.fillRect(from, bottom - h, Math.max(1, to - from - 1), h);
      }
    };
    frame = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(frame);
      ctx.clearRect(0, 0, width, HEIGHT);
    };
  }, [spectrumOn, width, scale]);

  const change = (index: number, patch: Partial<EqBand>) => onBandChange(index, { ...chain.bands[index], ...patch });

  // Scrolling over a node changes its Q (a native listener: React's wheel events can't stop the page scrolling).
  const bandsRef = useRef(chain.bands);
  const onBandChangeRef = useRef(onBandChange);
  useEffect(() => {
    bandsRef.current = chain.bands;
    onBandChangeRef.current = onBandChange;
  });
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg || disabled) return;
    const onWheel = (event: WheelEvent) => {
      const node = (event.target as Element).closest?.("[data-band]");
      if (!node) return;
      const index = Number(node.getAttribute("data-band"));
      const band = bandsRef.current[index];
      if (!band || !hasQ(band.type) || graphic) return;
      event.preventDefault();
      const factor = event.deltaY < 0 ? 1.1 : 1 / 1.1;
      onBandChangeRef.current(index, { ...band, q: round(clamp(band.q * factor, Q_MIN, Q_MAX), 2) });
    };
    svg.addEventListener("wheel", onWheel, { passive: false });
    return () => svg.removeEventListener("wheel", onWheel);
  }, [disabled, graphic]);

  const pointFor = (event: PointerEvent) => {
    const rect = svgRef.current!.getBoundingClientRect();
    return { px: ((event.clientX - rect.left) / rect.width) * width, py: ((event.clientY - rect.top) / rect.height) * HEIGHT };
  };
  const onPointerDown = (index: number) => (event: PointerEvent<SVGGElement>) => {
    if (disabled || event.button > 0) return;
    event.preventDefault();
    onSelect(index);
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
    drag.current = { index, pointer: event.pointerId };
  };
  const onPointerMove = (index: number) => (event: PointerEvent<SVGGElement>) => {
    if (!drag.current || drag.current.index !== index || drag.current.pointer !== event.pointerId) return;
    const band = chain.bands[index];
    const { px, py } = pointFor(event);
    const patch: Partial<EqBand> = {};
    if (!graphic) patch.freq = roundFreq(scale.freqAt(px));
    if (hasGain(band.type)) patch.gain = round(clamp(scale.dbAt(py), -gainLimit, gainLimit), graphic ? 0 : 1);
    if ((patch.freq ?? band.freq) !== band.freq || (patch.gain ?? band.gain) !== band.gain) change(index, patch);
  };
  const endDrag = (event: PointerEvent<SVGGElement>) => {
    if (drag.current?.pointer === event.pointerId) drag.current = null;
  };
  const onKeyDown = (index: number) => (event: KeyboardEvent<SVGGElement>) => {
    if (disabled) return;
    const band = chain.bands[index];
    const big = event.shiftKey;
    let patch: Partial<EqBand> | null = null;
    if ((event.key === "ArrowLeft" || event.key === "ArrowRight") && !graphic) {
      const steps = (event.key === "ArrowRight" ? 1 : -1) * (big ? 4 : 1);
      patch = { freq: clamp(roundFreq(band.freq * 2 ** (steps / 12)), FREQ_MIN_HZ, FREQ_MAX_HZ) };
    } else if ((event.key === "ArrowUp" || event.key === "ArrowDown") && hasGain(band.type)) {
      const step = (event.key === "ArrowUp" ? 1 : -1) * (graphic ? (big ? 3 : 1) : big ? 3 : 0.5);
      patch = { gain: round(clamp(band.gain + step, -gainLimit, gainLimit), 1) };
    } else if ((event.key === "PageUp" || event.key === "PageDown") && hasQ(band.type) && !graphic) {
      const factor = (event.key === "PageUp" ? 1 : -1) * (big ? 1.5 : 1.1);
      patch = { q: round(clamp(factor > 0 ? band.q * factor : band.q / -factor, Q_MIN, Q_MAX), 2) };
    } else if (event.key === "Enter" || event.key === " ") {
      onSelect(index);
      event.preventDefault();
      return;
    }
    if (patch) {
      event.preventDefault();
      onSelect(index);
      change(index, patch);
    }
  };

  const dbTicks = graphic ? [-12, -6, 0, 6, 12] : [-24, -12, 0, 12, 24];
  const hint = graphic
    ? "Drag a band up or down, or focus it and use the up and down arrow keys (Shift for bigger steps)."
    : "Drag a band to change its frequency and gain, scroll over it to change its Q, or focus it and use the arrow keys (left and right for frequency, up and down for gain, Page Up and Page Down for Q; Shift for bigger steps).";

  return (
    <div ref={wrapRef} className="relative min-w-0 select-none" data-testid="eq-curve">
      <p id={hintId} className="sr-only">
        {hint}
      </p>
      <canvas ref={canvasRef} aria-hidden className={cn("pointer-events-none absolute inset-0 text-muted-foreground", !spectrumOn && "hidden")} style={{ width, height: HEIGHT }} />
      <svg ref={svgRef} role="group" aria-label={label} width={width} height={HEIGHT} viewBox={`0 0 ${width} ${HEIGHT}`} className="relative block max-w-full overflow-visible">
        <defs>
          <clipPath id={`${hintId}-clip`}>
            <rect x={PAD.l} y={PAD.t} width={scale.plotW} height={scale.plotH} />
          </clipPath>
        </defs>
        <g aria-hidden className="text-muted-foreground">
          {FREQ_TICKS.map((f) => (
            <g key={f}>
              <line x1={scale.x(f)} x2={scale.x(f)} y1={PAD.t} y2={PAD.t + scale.plotH} className="stroke-border" strokeWidth={1} />
              {(scale.plotW >= 360 || MAIN_TICKS.has(f)) && (
                <text x={scale.x(f)} y={HEIGHT - 6} textAnchor="middle" className="fill-muted-foreground text-[10px]">
                  {f >= 1000 ? `${f / 1000}k` : f}
                </text>
              )}
            </g>
          ))}
          {dbTicks.map((db) => (
            <g key={db}>
              <line x1={PAD.l} x2={PAD.l + scale.plotW} y1={scale.y(db)} y2={scale.y(db)} className={db === 0 ? "stroke-muted-foreground/60" : "stroke-border"} strokeWidth={1} />
              <text x={PAD.l - 6} y={scale.y(db) + 3} textAnchor="end" className="fill-muted-foreground text-[10px] tabular-nums">
                {db > 0 ? `+${db}` : db}
              </text>
            </g>
          ))}
        </g>
        <g aria-hidden clipPath={`url(#${hintId}-clip)`}>
          <path d={area} className="fill-chart/15" />
          {total && <path d={path(total)} fill="none" className="stroke-foreground/70" strokeWidth={1.5} strokeDasharray="5 4" data-testid="eq-curve-total" />}
          <path d={path(own)} fill="none" className="stroke-chart" strokeWidth={2.25} strokeLinejoin="round" data-testid="eq-curve-path" />
        </g>
        {chain.bands.map((band, i) => {
          const cx = scale.x(band.freq);
          const cy = hasGain(band.type) ? scale.y(band.gain) : zeroY;
          const active = selected === i;
          return (
            <g
              key={i}
              role="button"
              tabIndex={disabled ? -1 : 0}
              aria-label={describeBand(band, i)}
              aria-describedby={hintId}
              aria-pressed={active}
              aria-disabled={disabled || undefined}
              data-band={i}
              data-testid="eq-node"
              onPointerDown={onPointerDown(i)}
              onPointerMove={onPointerMove(i)}
              onPointerUp={endDrag}
              onPointerCancel={endDrag}
              onKeyDown={onKeyDown(i)}
              onFocus={() => setFocused(i)}
              onBlur={() => setFocused((f) => (f === i ? null : f))}
              className={cn("outline-none", disabled ? "cursor-not-allowed" : "cursor-grab active:cursor-grabbing")}
              style={{ touchAction: "none" }}
              opacity={band.enabled ? 1 : 0.5}
            >
              <circle cx={cx} cy={cy} r={18} fill="transparent" />
              {focused === i && <circle cx={cx} cy={cy} r={11} fill="none" className="stroke-ring" strokeWidth={2.5} />}
              <circle cx={cx} cy={cy} r={active ? 7.5 : 6} className={active ? "fill-chart stroke-chart" : "fill-background stroke-chart"} strokeWidth={2} />
              <text x={cx} y={cy - 12} textAnchor="middle" aria-hidden className="pointer-events-none fill-foreground text-[10px] font-medium tabular-nums">
                {i + 1}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}
