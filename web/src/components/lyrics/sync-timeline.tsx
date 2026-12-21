"use client";

import { useQuery } from "@tanstack/react-query";
import { Crosshair, Minus, Plus, Repeat1, ZoomIn, ZoomOut } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { Button } from "@/components/ui/button";
import { tracksApi } from "@/lib/api/endpoints";
import {
  describeSelection,
  edgeTime,
  moveSelection,
  nudgeEdge,
  segments as segmentsOf,
  shiftAll,
  type Cursor,
  type Edge,
  type MarkStyle,
  type Segment,
  type Selection,
  type SyncDoc,
  type SyncMode,
} from "@/lib/lyrics/sync";
import { PLAYHEAD_AT, ZOOMS, holdProgress, rulerTicks, waveformPath, waveformSlice } from "@/lib/lyrics/timeline";
import { readPosition } from "@/lib/player/position";
import { WAVEFORM_STALE_MS, waveformKey } from "@/lib/player/waveform";
import { cn } from "@/lib/utils";
import { effectiveSpeed } from "@/stores/playback-settings-store";
import { usePlayerStore } from "@/stores/player-store";

const HEIGHT = 112;
const DEFAULT_WIDTH = 600;
const seconds = (ms: number) => `${(ms / 1000).toFixed(2)} s`;
const same = (a: Selection | null, b: Selection | null) => Boolean(a && b && a.line === b.line && a.word === b.word);

function reducedMotion(): boolean {
  return typeof window !== "undefined" && Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
}

/** The song position in ms: the media element's exact one when this browser plays, else the store's. */
function positionMs(): number {
  return (readPosition() ?? usePlayerStore.getState().currentTime) * 1000;
}

/**
 * The held word's fill: it grows across the word for as long as the key is held (towards how long the word takes
 * to sing), so holding visibly does something. With reduced motion it's a steady highlight instead.
 */
export function HoldFill({ since, text }: { since: number; text: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || reducedMotion()) return;
    let frame = 0;
    const tick = () => {
      el.style.transform = `scaleX(${holdProgress(performance.now() - since, text, effectiveSpeed())})`;
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [since, text]);
  return <span ref={ref} aria-hidden className="pointer-events-none absolute inset-0 origin-left rounded bg-primary/40" style={{ transform: reducedMotion() ? "none" : "scaleX(0)" }} data-testid="sync-hold-fill" />;
}

type Drag = { kind: "edge"; sel: Selection; edge: Edge; ms: number; moved: boolean } | { kind: "pan"; x: number; center: number; moved: boolean };

/**
 * The live timeline under the sync editor: the song's waveform around the playhead (a time ruler when there's no
 * waveform), the playhead, the word being held drawn as it grows, and the marks already made, with their text (start
 * markers when tapping or syncing by line). Marks can be selected, their edges dragged or moved with the arrow keys,
 * and the strip panned or clicked to seek while the song is paused.
 */
export function SyncTimeline({
  trackId,
  doc,
  mode,
  style,
  held,
  selected,
  playing,
  durationMs,
  disabled,
  onSelect,
  onEdge,
  onMove,
  onSeek,
}: {
  trackId: string;
  doc: SyncDoc;
  mode: SyncMode;
  style: MarkStyle;
  /** The word being held, and since when (performance.now()). */
  held: { cursor: Cursor; since: number } | null;
  selected: Selection | null;
  playing: boolean;
  durationMs: number;
  disabled?: boolean;
  onSelect: (sel: Selection | null) => void;
  /** Put an edge at a time (a drag let go, or an arrow key on an edge). */
  onEdge: (sel: Selection, edge: Edge, ms: number) => void;
  /** Move a whole mark (arrow keys on it). */
  onMove: (sel: Selection, delta: number) => void;
  onSeek: (ms: number) => void;
}) {
  const [zoom, setZoom] = useState(1);
  const [width, setWidth] = useState(DEFAULT_WIDTH);
  const [pinned, setPinned] = useState<number | null>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [bucket, setBucket] = useState(0);
  const px = ZOOMS[zoom];
  const windowMs = width / px;
  const stripRef = useRef<HTMLDivElement>(null);
  const innerRef = useRef<HTMLDivElement>(null);
  const playheadRef = useRef<HTMLDivElement>(null);
  const liveRef = useRef<HTMLDivElement>(null);
  const startRef = useRef(0);
  const markers = mode === "lines" || style === "tap";
  const waveform = useQuery({
    queryKey: waveformKey(trackId),
    queryFn: ({ signal }) => tracksApi.waveform(trackId, signal),
    staleTime: WAVEFORM_STALE_MS,
    gcTime: WAVEFORM_STALE_MS,
    retry: false,
  });

  useEffect(() => {
    const el = stripRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => entry.contentRect.width > 0 && setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // Pressing play follows the playhead again.
  const [wasPlaying, setWasPlaying] = useState(playing);
  if (playing !== wasPlaying) {
    setWasPlaying(playing);
    if (playing && drag === null) setPinned(null);
  }

  // A mark selected while paused comes into view.
  const selectedKey = selected ? `${selected.line}:${selected.word}` : "";
  const [lastSelected, setLastSelected] = useState(selectedKey);
  if (selectedKey !== lastSelected) {
    setLastSelected(selectedKey);
    const at = selected && !playing ? edgeTime(doc, selected, "start") : null;
    if (at !== null) {
      const center = pinned ?? usePlayerStore.getState().currentTime * 1000;
      const left = center - PLAYHEAD_AT * windowMs;
      if (at < left || at > left + windowMs * 0.9) setPinned(at);
    }
  }

  // Every frame: the strip scrolls under the playhead (or stays where it was pinned), the held word grows.
  const heldStart = held ? (doc.lines[held.cursor.line]?.words[held.cursor.word]?.start ?? null) : null;
  useEffect(() => {
    let frame = 0;
    let lastBucket = Number.NaN;
    const tick = () => {
      const pos = positionMs();
      const center = pinned ?? pos;
      const start = center - (PLAYHEAD_AT * width) / px;
      startRef.current = start;
      if (innerRef.current) innerRef.current.style.transform = `translate3d(${(-start * px).toFixed(1)}px,0,0)`;
      if (playheadRef.current) playheadRef.current.style.transform = `translateX(${((pos - start) * px).toFixed(1)}px)`;
      if (liveRef.current && heldStart !== null) liveRef.current.style.width = `${Math.max(2, (pos - heldStart) * px).toFixed(1)}px`;
      const b = Math.floor(start / (width / px));
      if (b !== lastBucket) {
        lastBucket = b;
        setBucket(b);
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [px, width, heldStart, pinned]);

  const from = (bucket - 1) * windowMs;
  const to = (bucket + 3) * windowMs;
  const shown = useMemo(() => {
    const all = segmentsOf(doc, mode, 0, doc.lines.length - 1, held?.cursor ?? null);
    return all.filter((s) => (s.end >= from && s.start <= to) || same(s, selected));
  }, [doc, mode, held, from, to, selected]);
  const ticks = useMemo(() => rulerTicks(from, to, px), [from, to, px]);
  const wave = useMemo(() => {
    const data = waveform.data;
    if (!data || data.bars.length === 0) return null;
    const span = Math.max(1, to - from);
    const count = Math.min(600, Math.max(16, Math.round((span * px) / 6)));
    return waveformPath(waveformSlice(data.bars, data.covers_ms || data.duration_ms || durationMs, from, to, count), span * px, HEIGHT - 28);
  }, [waveform.data, from, to, px, durationMs]);

  const timeAt = (clientX: number) => {
    const rect = stripRef.current?.getBoundingClientRect();
    return startRef.current + (clientX - (rect?.left ?? 0)) / px;
  };
  const clamp = (ms: number) => Math.max(0, durationMs > 0 ? Math.min(durationMs, ms) : ms);

  const startEdgeDrag = (event: ReactPointerEvent, sel: Selection, edge: Edge, ms: number) => {
    if (disabled) return;
    event.preventDefault();
    event.stopPropagation();
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
    setPinned(startRef.current + (PLAYHEAD_AT * width) / px); // freeze the view while dragging
    setDrag({ kind: "edge", sel, edge, ms, moved: false });
  };
  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (disabled || event.button !== 0 || (event.target as Element).closest("button,[role='slider']")) return;
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
    setDrag({ kind: "pan", x: event.clientX, center: startRef.current + (PLAYHEAD_AT * width) / px, moved: false });
  };
  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!drag) return;
    if (drag.kind === "edge") setDrag({ ...drag, ms: clamp(timeAt(event.clientX)), moved: true });
    else {
      const dx = event.clientX - drag.x;
      if (!drag.moved && Math.abs(dx) < 4) return;
      setDrag({ ...drag, moved: true });
      setPinned(Math.max(0, drag.center - dx / px));
    }
  };
  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!drag) return;
    if (drag.kind === "edge") {
      if (drag.moved) onEdge(drag.sel, drag.edge, Math.round(drag.ms));
    } else if (!drag.moved) onSeek(clamp(timeAt(event.clientX)));
    setDrag(null);
  };

  const edgeKeys = (event: ReactKeyboardEvent, sel: Selection, edge: Edge, ms: number) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const step = event.shiftKey ? 100 : 10;
    onEdge(sel, edge, ms + (event.key === "ArrowLeft" ? -step : step));
  };
  const markKeys = (event: ReactKeyboardEvent, sel: Selection) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const step = event.shiftKey ? 100 : 10;
    onMove(sel, event.key === "ArrowLeft" ? -step : step);
  };

  const draft = (s: Segment): { start: number; end: number } => {
    if (drag?.kind !== "edge" || !same(drag.sel, s)) return { start: s.start, end: s.end };
    return drag.edge === "start" ? { start: Math.min(drag.ms, s.end - 1), end: s.end } : { start: s.start, end: Math.max(drag.ms, s.start + 1) };
  };

  const handle = (sel: Selection, edge: Edge, ms: number, label: string) => (
    <div
      key={edge}
      role="slider"
      tabIndex={disabled ? -1 : 0}
      aria-label={`${edge === "start" ? "Start" : "End"} of ${label}`}
      aria-valuemin={0}
      aria-valuemax={Math.max(Math.round(durationMs), Math.round(ms))}
      aria-valuenow={Math.round(ms)}
      aria-valuetext={seconds(ms)}
      aria-disabled={disabled || undefined}
      className="absolute top-7 z-[3] h-16 w-5 -translate-x-1/2 cursor-ew-resize touch-none rounded outline-none focus-visible:ring-2 focus-visible:ring-ring"
      style={{ left: ms * px }}
      onPointerDown={(e) => startEdgeDrag(e, sel, edge, ms)}
      onKeyDown={(e) => edgeKeys(e, sel, edge, ms)}
      data-testid={`sync-handle-${edge}`}
    >
      <span aria-hidden className="absolute inset-y-1 left-1/2 w-1.5 -translate-x-1/2 rounded-full bg-primary ring-2 ring-background" />
    </div>
  );

  const heldWord = held ? doc.lines[held.cursor.line]?.words[held.cursor.word] : null;
  const noWave = waveform.isError || (waveform.data && waveform.data.bars.length === 0);

  return (
    <div className="grid gap-1.5">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-xs text-muted-foreground">{noWave ? "Timeline (no waveform for this song yet)" : "Timeline"}</span>
        {held && heldWord && (
          <span className="flex items-center gap-1 rounded-full bg-primary/15 px-2 py-0.5 text-xs font-medium" data-testid="sync-recording">
            <span aria-hidden className="size-2 rounded-full bg-primary motion-safe:animate-pulse" /> Marking “{heldWord.text.trim()}”
          </span>
        )}
        <span className="ml-auto flex items-center gap-1">
          {pinned !== null && (
            <Button size="sm" variant="ghost" onClick={() => setPinned(null)}>
              <Crosshair aria-hidden /> Follow the song
            </Button>
          )}
          <Button size="icon-sm" variant="ghost" aria-label="Zoom out" disabled={zoom === 0} onClick={() => setZoom(zoom - 1)}>
            <ZoomOut aria-hidden />
          </Button>
          <Button size="icon-sm" variant="ghost" aria-label="Zoom in" disabled={zoom === ZOOMS.length - 1} onClick={() => setZoom(zoom + 1)}>
            <ZoomIn aria-hidden />
          </Button>
        </span>
      </div>
      <div
        ref={stripRef}
        role="group"
        aria-label="Timeline: the marks around the playhead"
        className={cn("relative select-none overflow-hidden rounded-xl border bg-muted/40 touch-pan-y", disabled && "opacity-60")}
        style={{ height: HEIGHT }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={() => setDrag(null)}
        data-sync-strip
        data-testid="sync-timeline"
        data-waveform={wave ? "true" : "false"}
      >
        <div ref={innerRef} className="absolute inset-y-0 left-0 will-change-transform" style={{ width: Math.max(1, durationMs * px) }}>
          {wave && (
            <svg aria-hidden className="pointer-events-none absolute" style={{ left: from * px, top: 22, width: (to - from) * px, height: HEIGHT - 28 }} viewBox={`0 0 ${(to - from) * px} ${HEIGHT - 28}`} preserveAspectRatio="none">
              <path d={wave} className="fill-muted-foreground/25" />
            </svg>
          )}
          {ticks.map((t) => (
            <span key={t.ms} aria-hidden className="pointer-events-none absolute top-0" style={{ left: t.ms * px }}>
              <span className={cn("absolute left-0 top-0 w-px bg-muted-foreground/50", t.label ? "h-3" : "h-1.5")} />
              {t.label && <span className="absolute left-1 top-0 text-[10px] leading-3 tabular-nums text-muted-foreground">{t.label}</span>}
            </span>
          ))}
          {shown.map((s, i) => {
            const { start, end } = draft(s);
            const isSel = same(s, selected);
            const sel = { line: s.line, word: s.word };
            const label = s.word === null ? `line ${s.line + 1}` : `“${s.text}”`;
            if (markers) {
              const next = shown[i + 1];
              const room = next ? Math.max(24, (next.start - start) * px - 6) : 160;
              return (
                <button
                  key={`${s.line}-${s.word}`}
                  type="button"
                  className={cn("absolute top-5 h-[5.5rem] -translate-x-px text-left outline-none focus-visible:ring-2 focus-visible:ring-ring", isSel ? "z-[2]" : "z-[1]")}
                  style={{ left: start * px, width: room }}
                  aria-label={`${s.word === null ? `Line ${s.line + 1}` : s.text}, starts at ${seconds(start)}`}
                  aria-pressed={isSel}
                  onClick={() => onSelect(isSel ? null : sel)}
                  onKeyDown={(e) => markKeys(e, sel)}
                  disabled={disabled}
                  data-testid="sync-marker"
                >
                  <span aria-hidden className={cn("absolute inset-y-0 left-0 w-0.5", isSel ? "bg-primary" : "bg-primary/60")} />
                  <span className={cn("absolute left-1.5 top-6 block max-w-full truncate rounded px-1 text-xs", isSel ? "bg-primary text-primary-foreground" : "bg-background/80")}>{s.text || "♪"}</span>
                </button>
              );
            }
            return (
              <button
                key={`${s.line}-${s.word}`}
                type="button"
                className={cn(
                  "absolute top-9 h-12 overflow-hidden rounded-md border px-1 text-left text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  isSel ? "z-[2] border-primary bg-primary text-primary-foreground" : "z-[1] border-primary/50 bg-primary/15 hover:bg-primary/25",
                )}
                style={{ left: start * px, width: Math.max(6, (end - start) * px) }}
                aria-label={`${s.text}, ${seconds(start)} to ${seconds(end)}`}
                aria-pressed={isSel}
                onClick={() => onSelect(isSel ? null : sel)}
                onKeyDown={(e) => markKeys(e, sel)}
                disabled={disabled}
                data-testid="sync-segment"
                data-selected={isSel ? "true" : undefined}
              >
                <span className="block truncate leading-[2.75rem]">{s.text}</span>
                <span className="sr-only">{label}</span>
              </button>
            );
          })}
          {selected &&
            (() => {
              const s = shown.find((x) => same(x, selected));
              if (!s) return null;
              const { start, end } = draft(s);
              const label = s.word === null ? `line ${s.line + 1}` : `“${s.text}”`;
              return markers ? handle(selected, "start", start, label) : [handle(selected, "start", start, label), handle(selected, "end", end, label)];
            })()}
          {held && heldStart !== null && !markers && (
            <div
              ref={liveRef}
              aria-hidden
              className="absolute top-9 z-[2] h-12 overflow-hidden rounded-md border-2 border-primary bg-primary/45 px-1 text-xs font-semibold"
              style={{ left: heldStart * px, width: 2 }}
              data-testid="sync-live-segment"
            >
              <span className="block truncate leading-[2.5rem]">{heldWord?.text.trim()}</span>
            </div>
          )}
        </div>
        <div ref={playheadRef} aria-hidden className="pointer-events-none absolute inset-y-0 left-0 z-[4] w-0.5 bg-foreground" data-testid="sync-playhead">
          <span className="absolute -left-1 top-0 size-2.5 rounded-full bg-foreground" />
        </div>
      </div>
    </div>
  );
}

function NudgeRow({ label, describe, onNudge, disabled }: { label: string; describe: string; onNudge: (delta: number) => void; disabled?: boolean }) {
  return (
    <div className="flex flex-wrap items-center gap-1" role="group" aria-label={`${label} ${describe}`}>
      <span className="w-12 shrink-0 text-xs text-muted-foreground">{label}</span>
      {[-100, -10, 10, 100].map((d) => (
        <Button
          key={d}
          size="sm"
          variant="outline"
          className="px-2 tabular-nums"
          disabled={disabled}
          onClick={() => onNudge(d)}
          aria-label={`${label} ${describe}: ${Math.abs(d)} ms ${d < 0 ? "earlier" : "later"}`}
        >
          {d < 0 ? <Minus aria-hidden /> : <Plus aria-hidden />}
          {Math.abs(d)}
        </Button>
      ))}
    </div>
  );
}

/**
 * Fixing marks: what's selected, moving it (or everything) and its start and end by 10 or 100 ms, and replaying its
 * line from a little before.
 */
export function SyncFixer({
  doc,
  mode,
  selected,
  onChange,
  onSelect,
  onReplay,
  allowEverything = false,
  disabled,
}: {
  doc: SyncDoc;
  mode: SyncMode;
  selected: Selection | null;
  onChange: (doc: SyncDoc, note: string) => void;
  onSelect: (sel: Selection | null) => void;
  onReplay: (line: number) => void;
  /** Without a selection, moving applies to everything (the review step). */
  allowEverything?: boolean;
  disabled?: boolean;
}) {
  if (!selected && !allowEverything) return null;
  const what = selected ? (selected.word === null ? `line ${selected.line + 1}` : `“${doc.lines[selected.line]?.words[selected.word]?.text.trim() ?? ""}”`) : "everything";
  const after = (next: SyncDoc) => (selected ? describeSelection(next, selected) : "every mark moved");
  const hasEnd = Boolean(selected && mode === "words" && edgeTime(doc, selected, "end") !== null);
  return (
    <div className="grid gap-1.5 rounded-xl border p-2" data-testid="sync-fixer">
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 flex-1 truncate text-sm font-medium" data-testid="sync-selection">
          {selected ? `Selected: ${describeSelection(doc, selected)}` : "Nothing selected: select a mark to fix it, or move everything"}
        </span>
        {selected && (
          <>
            <Button size="sm" variant="ghost" disabled={disabled} onClick={() => onReplay(selected.line)}>
              <Repeat1 aria-hidden /> Play this line
            </Button>
            <Button size="sm" variant="ghost" onClick={() => onSelect(null)}>
              {allowEverything ? "All" : "Done"}
            </Button>
          </>
        )}
      </div>
      <NudgeRow
        label="Move"
        describe={what}
        disabled={disabled}
        onNudge={(d) => {
          const next = selected ? moveSelection(doc, selected, d) : shiftAll(doc, d);
          onChange(next, after(next));
        }}
      />
      {selected && (
        <NudgeRow
          label="Start"
          describe={`of ${what}`}
          disabled={disabled}
          onNudge={(d) => {
            const next = nudgeEdge(doc, selected, "start", d);
            onChange(next, after(next));
          }}
        />
      )}
      {selected && hasEnd && (
        <NudgeRow
          label="End"
          describe={`of ${what}`}
          disabled={disabled}
          onNudge={(d) => {
            const next = nudgeEdge(doc, selected, "end", d);
            onChange(next, after(next));
          }}
        />
      )}
      <p className="text-xs text-muted-foreground">
        On the timeline: drag the edges of the selected mark, or use the arrow keys on a mark (with Shift: 100 ms) and on its edges.
      </p>
    </div>
  );
}
