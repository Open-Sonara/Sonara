"use client";

import { useRef, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { formatTime, markersOf, moveMarker, nudgeFor, snap, spokenLength, type DraftChapter, type Marker } from "@/lib/compilations/compilations";
import { cn } from "@/lib/utils";

function markerLabel(chapters: DraftChapter[], marker: Marker): string {
  const name = (i: number) => `chapter ${i + 1}${chapters[i]?.title ? ` “${chapters[i].title}”` : ""}`;
  const start = marker.refs.find((r) => r.edge === "start");
  const end = marker.refs.find((r) => r.edge === "end");
  if (start && end) return `Boundary between ${name(end.index)} and ${name(start.index)}`;
  if (start) return `Start of ${name(start.index)}`;
  return `End of ${name(end!.index)}`;
}

/**
 * The whole recording as a bar: a segment per chapter, a marker at every boundary. Markers can be dragged (whole
 * seconds; Shift for tenths) or focused and moved with the keyboard (arrows ±1 s, Shift ±0.1 s, Page Up/Down ±10 s).
 */
export function Timeline({
  chapters,
  durationMs,
  playheadMs,
  previewing,
  onChange,
  onSeek,
  disabled,
}: {
  chapters: DraftChapter[];
  durationMs: number;
  playheadMs: number | null;
  previewing: boolean;
  onChange: (next: DraftChapter[]) => void;
  onSeek?: (ms: number) => void;
  disabled?: boolean;
}) {
  const barRef = useRef<HTMLDivElement>(null);
  const drag = useRef<{ marker: Marker } | null>(null);
  const pct = (ms: number) => `${Math.min(100, Math.max(0, (ms / Math.max(1, durationMs)) * 100))}%`;
  const msAt = (clientX: number) => {
    const rect = barRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0) return 0;
    return ((clientX - rect.left) / rect.width) * durationMs;
  };
  const markers = markersOf(chapters);

  const onMarkerDown = (marker: Marker) => (e: ReactPointerEvent<HTMLDivElement>) => {
    if (disabled) return;
    e.preventDefault();
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    e.currentTarget.focus();
    drag.current = { marker };
  };
  const onMarkerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!drag.current) return;
    onChange(moveMarker(chapters, drag.current.marker, snap(msAt(e.clientX), e.shiftKey), durationMs));
  };
  const onMarkerUp = () => {
    drag.current = null;
  };
  const onMarkerKey = (marker: Marker) => (e: KeyboardEvent<HTMLDivElement>) => {
    if (disabled) return;
    let target: number | null = null;
    const delta = nudgeFor(e.key, e.shiftKey);
    if (delta !== null) target = marker.ms + delta;
    else if (e.key === "Home") target = 0;
    else if (e.key === "End") target = durationMs;
    if (target === null) return;
    e.preventDefault();
    onChange(moveMarker(chapters, marker, target, durationMs));
  };

  return (
    <div className="grid gap-2" data-testid="timeline">
      <div
        ref={barRef}
        className={cn("relative h-14 touch-none rounded-xl border bg-muted/40 select-none", disabled && "opacity-70")}
        role="group"
        aria-label={`Timeline of the whole recording, ${spokenLength(durationMs)}. Focus a marker and use the arrow keys (Shift for tenths of a second, Page Up and Page Down for 10 seconds) to move it.`}
        onPointerDown={(e) => {
          if (!onSeek || disabled || e.target !== e.currentTarget) return;
          onSeek(Math.round(msAt(e.clientX)));
        }}
      >
        {chapters.map((c, i) => (
          <div
            key={c.key}
            aria-hidden
            title={`${i + 1}. ${c.title || "Untitled"} · ${formatTime(c.start_ms)}–${formatTime(c.end_ms)}`}
            className={cn(
              "pointer-events-none absolute inset-y-1 overflow-hidden rounded-md border px-1 text-[0.65rem] leading-[2.9rem] font-medium",
              c.excluded ? "border-border bg-muted text-muted-foreground line-through" : "border-brand/50 bg-brand/20 text-foreground",
              c.uncertain && "border-dashed border-warning",
            )}
            style={{ left: pct(c.start_ms), width: `calc(${pct(c.end_ms - c.start_ms)} - 1px)` }}
            data-testid="timeline-segment"
            data-excluded={c.excluded || undefined}
            data-uncertain={c.uncertain || undefined}
          >
            {i + 1}
          </div>
        ))}
        {markers.map((m, i) => (
          <div
            key={`${m.refs.map((r) => `${r.index}${r.edge}`).join("-")}-${i}`}
            role="slider"
            tabIndex={disabled ? -1 : 0}
            aria-label={markerLabel(chapters, m)}
            aria-valuemin={0}
            aria-valuemax={Math.round(durationMs / 1000)}
            aria-valuenow={Math.round(m.ms / 100) / 10}
            aria-valuetext={formatTime(m.ms)}
            aria-disabled={disabled || undefined}
            onPointerDown={onMarkerDown(m)}
            onPointerMove={onMarkerMove}
            onPointerUp={onMarkerUp}
            onPointerCancel={onMarkerUp}
            onKeyDown={onMarkerKey(m)}
            className="group absolute inset-y-0 z-10 -ml-2 w-4 cursor-ew-resize rounded outline-none focus-visible:ring-2 focus-visible:ring-ring"
            style={{ left: pct(m.ms) }}
            data-testid="timeline-marker"
          >
            <span aria-hidden className="absolute inset-y-0 left-1/2 w-0.5 -translate-x-1/2 bg-foreground/70 group-hover:bg-foreground group-focus-visible:bg-brand" />
          </div>
        ))}
        {previewing && playheadMs !== null && (
          <div aria-hidden className="pointer-events-none absolute inset-y-0 z-20 w-0.5 bg-destructive" style={{ left: pct(playheadMs) }} data-testid="timeline-playhead" />
        )}
      </div>
      <div className="flex justify-between text-xs text-muted-foreground tabular-nums" aria-hidden>
        <span>0:00</span>
        <span>{formatTime(durationMs)}</span>
      </div>
    </div>
  );
}
