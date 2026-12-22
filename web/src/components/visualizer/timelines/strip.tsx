"use client";

/**
 * Sonara Visualizer (Phase 44): the timeline itself. One row each for the time ruler, the song's loudness, the parts the
 * stored analysis proposes ("Estimated"), the markers and every track with its keys, in one strip that scrolls sideways
 * under fixed names. The playhead follows the player (or the editor's own position while the song plays elsewhere).
 *
 * Mouse and touch: click to go to a moment, drag across the loudness to choose a part to loop, drag markers, their ends and
 * keys, double-click a track to add a key. Keyboard: every marker, key and proposal is a button; the arrow keys move it
 * (Shift: a second; with snapping on: to the next beat), Delete removes it. Only what is in view is drawn, so long songs
 * with many keys stay quick; the list under the editor holds everything.
 */
import { Crosshair } from "lucide-react";
import { type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent, type ReactNode, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { clock, rulerTicks } from "@/lib/lyrics/timeline";
import { cn } from "@/lib/utils";
import { formatTime, round, type Selection, sameSelection, snapToBeat } from "@/lib/viz-app/timelines/edit";
import { columns, type Loudness } from "@/lib/viz-app/timelines/wave";
import type { Marker, TimelineDocument, TimelineTrack } from "@/lib/visualizer/scene/types";

export const LABEL_WIDTH = 168;
/** Room before 0:00, so a key at the very start isn't half under the names. */
const PAD = 12;
const ROW = { ruler: 26, wave: 64, estimated: 30, markers: 38, track: 34 } as const;
/** Pixels a pointer has to move before a press becomes a drag. */
const DRAG_PX = 4;
/** How close to a beat a dragged item snaps, in pixels. */
const SNAP_PX = 10;

export interface LaneInfo {
  track: TimelineTrack;
  /** "Preset", "Bars: Gap". */
  name: string;
  /** How a key's value reads: "Aurora", "0.4×". */
  valueText(value: number | string): string;
  /** 0–1 for drawing a number track's curve; null for choices. */
  norm: ((value: number) => number) | null;
  /** Samples of a number track between two times (the engine's own interpolation). */
  sample: ((from: number, to: number, count: number) => (number | null)[]) | null;
  /** Switch and menu for the track, in the name column. */
  header: ReactNode;
}

interface Drag {
  kind: "marker" | "end" | "key" | "region";
  sel: Selection | null;
  x: number;
  origin: number;
  time: number;
  moved: boolean;
}

export interface StripProps {
  doc: TimelineDocument;
  length: number;
  pxPerSec: number;
  loudness: Loudness | null;
  /** Proposals still open (not taken, not dismissed). */
  proposals: readonly Marker[];
  beats: readonly number[];
  snap: boolean;
  selection: Selection | null;
  loop: { from: number; to: number } | null;
  /** Where the song is now (read every frame). */
  position(): number;
  lanes: readonly LaneInfo[];
  readOnly: boolean;
  markerLabel(marker: Marker): string;
  onSelect(selection: Selection | null): void;
  onSeek(seconds: number): void;
  onMove(selection: Selection, time: number): void;
  onMoveEnd(markerId: string, end: number): void;
  onNudge(selection: Selection, direction: -1 | 1, big: boolean): void;
  onDelete(selection: Selection): void;
  onRegion(region: { from: number; to: number } | null): void;
  onAddKey(trackId: string, time: number): void;
}

function useWidth(ref: React.RefObject<HTMLElement | null>): number {
  const [width, setWidth] = useState(800);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => entry.contentRect.width > 0 && setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref]);
  return width;
}

/** The song's loudness for the part in view, drawn in the theme's muted color. */
function WaveCanvas({ loudness, from, to, width, height }: { loudness: Loudness | null; from: number; to: number; width: number; height: number }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ratio = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.max(1, Math.round(width * ratio));
    canvas.height = Math.max(1, Math.round(height * ratio)); // which also clears it
    if (!loudness) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    const count = Math.max(1, Math.floor(width / 2));
    const values = columns(loudness, from, to, count);
    ctx.fillStyle = getComputedStyle(canvas).color;
    const mid = height / 2;
    for (let i = 0; i < count; i += 1) {
      const h = Math.max(0.5, values[i] * (mid - 2));
      ctx.fillRect(i * 2, mid - h, 1.5, h * 2);
    }
  }, [loudness, from, to, width, height]);
  return <canvas ref={ref} aria-hidden className="pointer-events-none block text-muted-foreground/70" style={{ width, height }} />;
}

function Row({ label, height, children, className, labelClassName }: { label: ReactNode; height: number; children: ReactNode; className?: string; labelClassName?: string }) {
  return (
    <div className={cn("flex", className)} style={{ height }}>
      <div className={cn("sticky left-0 z-[6] flex shrink-0 items-center gap-1 border-r bg-background px-2 text-xs", labelClassName)} style={{ width: LABEL_WIDTH }}>
        {label}
      </div>
      <div className="relative min-w-0 flex-1">
        <div className="absolute inset-y-0 right-0" style={{ left: PAD }}>
          {children}
        </div>
      </div>
    </div>
  );
}

export function TimelineStrip(props: StripProps) {
  const { doc, length, pxPerSec: px, loudness, proposals, beats, snap, selection, loop, position, lanes, readOnly, markerLabel } = props;
  const scroller = useRef<HTMLDivElement>(null);
  const playhead = useRef<HTMLDivElement>(null);
  const [scroll, setScroll] = useState(0);
  const [follow, setFollow] = useState(true);
  const [drag, setDrag] = useState<Drag | null>(null);
  const ours = useRef(false);
  const view = useWidth(scroller);
  const laneWidth = Math.max(1, view - LABEL_WIDTH);
  const contentWidth = Math.max(laneWidth, Math.ceil(length * px) + 2 * PAD);
  /** Where the lanes' view starts, in their own pixels (the sticky loudness is drawn from there). */
  const viewX = Math.max(0, scroll - PAD);
  const from = Math.max(0, viewX / px - 2);
  const to = Math.min(length, (viewX + laneWidth) / px + 2);
  const shown = (t: number, end = t) => end >= from && t <= to;

  // Every frame: the playhead, and the view follows it while the song plays unless somebody scrolled away.
  useEffect(() => {
    let frame = 0;
    const tick = () => {
      const t = position();
      if (playhead.current) playhead.current.style.transform = `translateX(${(t * px).toFixed(1)}px)`;
      const el = scroller.current;
      if (el && follow && !drag) {
        const x = t * px;
        if (x < el.scrollLeft || x > el.scrollLeft + laneWidth * 0.85) {
          ours.current = true;
          el.scrollLeft = Math.max(0, x - laneWidth * 0.3);
        }
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [position, px, follow, drag, laneWidth]);

  // A new zoom keeps the playhead where it was on the screen.
  const lastPx = useRef(px);
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el || lastPx.current === px) return;
    const t = position();
    const onScreen = t * lastPx.current - el.scrollLeft;
    lastPx.current = px;
    ours.current = true;
    el.scrollLeft = Math.max(0, t * px - onScreen);
  }, [px, position]);

  // The selected entry comes into view.
  const selTime = useMemo(() => {
    if (!selection) return null;
    if (selection.kind === "marker") return doc.markers.find((m) => m.id === selection.id)?.time ?? null;
    if (selection.kind === "proposal") return proposals.find((m) => m.id === selection.id)?.time ?? null;
    return doc.tracks.find((t) => t.id === selection.track)?.keys[selection.index]?.time ?? null;
  }, [selection, doc, proposals]);
  useEffect(() => {
    const el = scroller.current;
    if (!el || selTime === null) return;
    const x = selTime * px;
    if (x < el.scrollLeft + 8 || x > el.scrollLeft + laneWidth - 24) {
      ours.current = true;
      el.scrollLeft = Math.max(0, x - laneWidth * 0.3);
    }
  }, [selTime, px, laneWidth]);

  const onScroll = () => {
    const el = scroller.current;
    if (!el) return;
    setScroll(el.scrollLeft);
    if (ours.current) ours.current = false;
    else setFollow(false);
  };

  const timeAt = (clientX: number) => {
    const el = scroller.current;
    const rect = el?.getBoundingClientRect();
    return Math.max(0, Math.min(length, ((el?.scrollLeft ?? 0) + clientX - (rect?.left ?? 0) - LABEL_WIDTH - PAD) / px));
  };
  const snapped = (t: number) => (snap ? snapToBeat(t, beats, SNAP_PX / px) : round(t));

  const begin = (event: ReactPointerEvent, kind: Drag["kind"], sel: Selection | null, origin: number) => {
    if (event.button !== 0) return;
    event.stopPropagation();
    // Read only: a click chooses what to look at, nothing moves.
    if (readOnly && kind !== "region") {
      if (sel) props.onSelect(sameSelection(selection, sel) ? selection : sel);
      return;
    }
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
    setDrag({ kind, sel, x: event.clientX, origin, time: origin, moved: false });
  };
  const move = (event: ReactPointerEvent) => {
    if (!drag) return;
    const dx = event.clientX - drag.x;
    if (!drag.moved && Math.abs(dx) < DRAG_PX) return;
    const t = drag.kind === "region" ? timeAt(event.clientX) : Math.max(0, Math.min(length, drag.origin + dx / px));
    setDrag({ ...drag, moved: true, time: drag.kind === "region" ? t : snapped(t) });
  };
  const end = () => {
    if (!drag) return;
    const d = drag;
    setDrag(null);
    if (d.kind === "region") {
      if (!d.moved) props.onSeek(d.origin);
      else props.onRegion({ from: round(Math.min(d.origin, d.time)), to: round(Math.max(d.origin, d.time)) });
      return;
    }
    if (!d.sel) return;
    if (!d.moved) {
      props.onSelect(sameSelection(selection, d.sel) ? selection : d.sel);
      return;
    }
    if (d.kind === "end" && d.sel.kind === "marker") props.onMoveEnd(d.sel.id, d.time);
    else props.onMove(d.sel, d.time);
    props.onSelect(d.sel);
  };

  const itemKeys = (event: ReactKeyboardEvent, sel: Selection) => {
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      if (readOnly || sel.kind === "proposal") return;
      event.preventDefault();
      props.onNudge(sel, event.key === "ArrowLeft" ? -1 : 1, event.shiftKey);
    } else if ((event.key === "Delete" || event.key === "Backspace") && !readOnly) {
      event.preventDefault();
      props.onDelete(sel);
    }
  };

  const draftTime = (sel: Selection, t: number) => (drag && drag.moved && drag.kind !== "end" && drag.kind !== "region" && sameSelection(drag.sel, sel) ? drag.time : t);
  const draftEnd = (id: string, t: number | undefined) => (drag && drag.moved && drag.kind === "end" && drag.sel?.kind === "marker" && drag.sel.id === id ? drag.time : t);

  const ticks = useMemo(() => rulerTicks(from * 1000, to * 1000, px / 1000), [from, to, px]);
  const beatTicks = useMemo(() => (px >= 24 ? beats.filter((b) => b >= from && b <= to) : []), [beats, from, to, px]);
  const region = drag?.kind === "region" && drag.moved ? { from: Math.min(drag.origin, drag.time), to: Math.max(drag.origin, drag.time) } : loop;

  return (
    <div className="grid gap-1.5">
      <div
        ref={scroller}
        onScroll={onScroll}
        onPointerMove={move}
        onPointerUp={end}
        onPointerCancel={() => setDrag(null)}
        className="scrollbar-thin relative select-none overflow-x-auto overflow-y-hidden rounded-xl border bg-background"
        data-testid="viz-timeline-strip"
        role="group"
        aria-label="Timeline"
      >
        <div className="relative" style={{ width: contentWidth + LABEL_WIDTH }}>
          {/* The ruler: click to go there. */}
          <Row label={<span className="text-muted-foreground">Time</span>} height={ROW.ruler} className="border-b">
            <div className="absolute inset-0 cursor-pointer" onPointerDown={(e) => begin(e, "region", null, timeAt(e.clientX))} data-testid="viz-timeline-ruler">
              {ticks.map((t) => (
                <span key={t.ms} aria-hidden className="pointer-events-none absolute top-0" style={{ left: (t.ms / 1000) * px }}>
                  <span className={cn("absolute left-0 top-0 w-px bg-muted-foreground/50", t.label ? "h-3" : "h-1.5")} />
                  {t.label && <span className="absolute left-1 top-0.5 text-[10px] leading-3 tabular-nums text-muted-foreground">{t.label}</span>}
                </span>
              ))}
              {beatTicks.map((b) => (
                <span key={b} aria-hidden className="pointer-events-none absolute bottom-0 h-1.5 w-px bg-primary/50" style={{ left: b * px }} />
              ))}
            </div>
          </Row>
          {/* The song's loudness: click to go there, drag to choose a part to loop. */}
          <Row label={<span className="text-muted-foreground">{loudness ? (loudness.basis === "stored" ? "Song" : "Song (rough)") : "Song"}</span>} height={ROW.wave} className="border-b">
            <div className="absolute inset-0 cursor-pointer" onPointerDown={(e) => begin(e, "region", null, timeAt(e.clientX))} data-testid="viz-timeline-wave">
              <div className="sticky" style={{ left: LABEL_WIDTH, width: laneWidth }}>
                <WaveCanvas loudness={loudness} from={viewX / px} to={(viewX + laneWidth) / px} width={laneWidth} height={ROW.wave - 1} />
              </div>
              {!loudness && <span className="pointer-events-none absolute top-1/2 -translate-y-1/2 text-xs text-muted-foreground" style={{ left: viewX + 8 }}>No loudness to show for this song yet.</span>}
              {loudness && loudness.covers < length - 1 && (
                <span className="pointer-events-none absolute inset-y-0 bg-muted/60" style={{ left: loudness.covers * px, width: (length - loudness.covers) * px }} title="Not analysed" />
              )}
            </div>
            {region && <div aria-hidden className="pointer-events-none absolute inset-y-0 border-x border-primary/60 bg-primary/10" style={{ left: region.from * px, width: Math.max(2, (region.to - region.from) * px) }} data-testid="viz-timeline-loop" />}
          </Row>
          {/* What the stored analysis hears: always estimates. */}
          {proposals.length > 0 && (
            <Row label={<span className="font-medium">Estimated</span>} height={ROW.estimated} className="border-b">
              {proposals
                .filter((p) => shown(p.time, p.end ?? p.time))
                .map((p) => {
                  const sel: Selection = { kind: "proposal", id: p.id };
                  const on = sameSelection(selection, sel);
                  const w = Math.max(18, ((p.end ?? p.time + 4) - p.time) * px - 2);
                  return (
                    <button
                      key={p.id}
                      type="button"
                      className={cn(
                        "absolute top-1 h-[22px] overflow-hidden rounded-md border border-dashed px-1.5 text-left text-[11px] leading-5 outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        on ? "z-[2] border-primary bg-primary/20" : "border-muted-foreground/40 bg-muted/60 hover:bg-muted",
                      )}
                      style={{ left: p.time * px + 1, width: w }}
                      aria-pressed={on}
                      aria-label={`Estimated: ${p.label}, ${formatTime(p.time, 1)} to ${formatTime(p.end ?? p.time, 1)}`}
                      onClick={() => props.onSelect(on ? null : sel)}
                      onKeyDown={(e) => itemKeys(e, sel)}
                      data-testid="viz-timeline-proposal"
                    >
                      <span className="block truncate">{p.label}</span>
                    </button>
                  );
                })}
            </Row>
          )}
          {/* Markers: drag to move, the selected one's end too. */}
          <Row label={<span className="font-medium">Markers</span>} height={ROW.markers} className="border-b">
            {doc.markers
              .filter((m) => shown(m.time, m.end ?? m.time) || sameSelection(selection, { kind: "marker", id: m.id }))
              .map((m) => {
                const sel: Selection = { kind: "marker", id: m.id };
                const on = sameSelection(selection, sel);
                const t = draftTime(sel, m.time);
                const until = draftEnd(m.id, m.end);
                const estimated = m.basis === "estimated";
                return (
                  <div key={m.id}>
                    {until !== undefined && until > t && (
                      <div aria-hidden className={cn("pointer-events-none absolute top-1 bottom-1 rounded-r-md", on ? "bg-primary/20" : "bg-primary/10", estimated && "border border-dashed border-primary/40")} style={{ left: t * px, width: (until - t) * px }} />
                    )}
                    <button
                      type="button"
                      className={cn(
                        "absolute top-1 bottom-1 flex max-w-48 min-w-6 items-center gap-1 rounded-r-md border-l-2 pr-1.5 pl-1 text-left text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        readOnly ? "cursor-pointer" : "cursor-grab touch-none",
                        on ? "z-[3] border-primary bg-primary text-primary-foreground" : "z-[2] border-primary bg-background/90 hover:bg-muted",
                      )}
                      style={{ left: t * px - 1 }}
                      aria-pressed={on}
                      aria-label={`${markerLabel(m)} at ${formatTime(m.time, 1)}${m.end ? ` to ${formatTime(m.end, 1)}` : ""}${estimated ? ", estimated" : ""}`}
                      onPointerDown={(e) => begin(e, "marker", sel, m.time)}
                      onKeyDown={(e) => itemKeys(e, sel)}
                      onClick={(e) => e.detail === 0 && props.onSelect(on ? null : sel)}
                      data-testid="viz-timeline-marker"
                    >
                      <span className="truncate">{m.label || markerLabel(m)}</span>
                      {estimated && <span className={cn("shrink-0 text-[10px]", on ? "text-primary-foreground/80" : "text-muted-foreground")}>Est.</span>}
                    </button>
                    {on && until !== undefined && !readOnly && (
                      <div
                        role="slider"
                        tabIndex={0}
                        aria-label={`End of ${markerLabel(m)}`}
                        aria-valuemin={round(t)}
                        aria-valuemax={round(length)}
                        aria-valuenow={round(until)}
                        aria-valuetext={formatTime(until, 2)}
                        className="absolute top-0 bottom-0 z-[4] w-5 -translate-x-1/2 cursor-ew-resize touch-none rounded outline-none focus-visible:ring-2 focus-visible:ring-ring"
                        style={{ left: until * px }}
                        onPointerDown={(e) => begin(e, "end", sel, until)}
                        onKeyDown={(e) => {
                          if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
                          e.preventDefault();
                          const step = e.shiftKey ? 1 : 0.1;
                          props.onMoveEnd(m.id, round(until + (e.key === "ArrowLeft" ? -step : step)));
                        }}
                        data-testid="viz-timeline-marker-end"
                      >
                        <span aria-hidden className="absolute inset-y-1 left-1/2 w-1.5 -translate-x-1/2 rounded-full bg-primary ring-2 ring-background" />
                      </div>
                    )}
                  </div>
                );
              })}
          </Row>
          {/* Tracks: keys; a number track draws its curve, a choice track its spans. */}
          {lanes.map((lane) => {
            const { track } = lane;
            const keys = track.keys.map((k, index) => ({ k, index })).filter(({ k, index }) => shown(k.time) || sameSelection(selection, { kind: "key", track: track.id, index }));
            const curve = lane.sample && lane.norm ? lane.sample(from, to, Math.max(2, Math.ceil(((to - from) * px) / 3))) : null;
            return (
              <Row key={track.id} label={lane.header} height={ROW.track} className={cn("border-b last:border-b-0", !track.enabled && "opacity-60")}>
                <div
                  className="absolute inset-0"
                  onDoubleClick={(e) => !readOnly && props.onAddKey(track.id, snapped(timeAt(e.clientX)))}
                  onPointerDown={(e) => e.button === 0 && e.target === e.currentTarget && begin(e, "region", null, timeAt(e.clientX))}
                  data-testid="viz-timeline-lane"
                  data-track={track.target}
                >
                  {curve && lane.norm && (
                    <svg aria-hidden className="pointer-events-none absolute inset-y-1" style={{ left: from * px, width: (to - from) * px, height: ROW.track - 8 }} viewBox={`0 0 ${Math.max(1, (to - from) * px)} ${ROW.track - 8}`} preserveAspectRatio="none">
                      <polyline
                        fill="none"
                        className="stroke-primary/60"
                        strokeWidth={1.5}
                        vectorEffect="non-scaling-stroke"
                        points={curve
                          .map((v, i) => (v === null ? null : `${((i / (curve.length - 1)) * (to - from) * px).toFixed(1)},${((1 - lane.norm!(v)) * (ROW.track - 8)).toFixed(1)}`))
                          .filter(Boolean)
                          .join(" ")}
                      />
                    </svg>
                  )}
                  {!lane.norm &&
                    track.keys.map((k, i) => {
                      const next = track.keys[i + 1]?.time ?? length;
                      if (!shown(k.time, next)) return null;
                      return (
                        <span key={`span-${k.time}`} aria-hidden className="pointer-events-none absolute top-1.5 bottom-1.5 overflow-hidden rounded-sm bg-accent/70 px-3 text-[11px] leading-[22px] text-muted-foreground" style={{ left: k.time * px, width: Math.max(0, (next - k.time) * px - 1) }}>
                          <span className="block truncate">{lane.valueText(k.value)}</span>
                        </span>
                      );
                    })}
                  {keys.map(({ k, index }) => {
                    const sel: Selection = { kind: "key", track: track.id, index };
                    const on = sameSelection(selection, sel);
                    const t = draftTime(sel, k.time);
                    return (
                      <button
                        key={`${index}:${k.time}`}
                        type="button"
                        className={cn(
                          "absolute top-1/2 z-[2] grid size-6 -translate-x-1/2 -translate-y-1/2 place-items-center rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring",
                          readOnly ? "cursor-pointer" : "cursor-grab touch-none",
                        )}
                        style={{ left: t * px }}
                        aria-pressed={on}
                        aria-label={`${lane.name} at ${formatTime(k.time, 1)}: ${lane.valueText(k.value)}`}
                        onPointerDown={(e) => begin(e, "key", sel, k.time)}
                        onKeyDown={(e) => itemKeys(e, sel)}
                        onClick={(e) => e.detail === 0 && props.onSelect(on ? null : sel)}
                        data-testid="viz-timeline-key"
                      >
                        <span aria-hidden className={cn("size-3 rotate-45 rounded-[2px] border-2", on ? "border-primary bg-primary ring-2 ring-primary/30" : "border-primary bg-background")} />
                      </button>
                    );
                  })}
                </div>
              </Row>
            );
          })}
          {/* The playhead over everything. */}
          <div aria-hidden className="pointer-events-none absolute inset-y-0 z-[5]" style={{ left: LABEL_WIDTH + PAD }}>
            <div ref={playhead} className="absolute inset-y-0 left-0 w-0.5 bg-foreground" data-testid="viz-timeline-playhead">
              <span className="absolute -left-1 top-0 size-2.5 rounded-full bg-foreground" />
            </div>
          </div>
        </div>
      </div>
      <div className="flex min-h-7 flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span className="tabular-nums">{clock(length * 1000)} in all</span>
        {snap && beats.length > 0 && <span>Snaps to the beats (estimated)</span>}
        {!follow && (
          <Button size="sm" variant="ghost" className="ml-auto" onClick={() => setFollow(true)}>
            <Crosshair aria-hidden /> Follow the song
          </Button>
        )}
      </div>
    </div>
  );
}
