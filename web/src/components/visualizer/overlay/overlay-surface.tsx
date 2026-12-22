"use client";

/**
 * Sonara Visualizer (Phase 44): what an overlay draws, on its own page (`/overlay#viz_…`) and in the builder's preview: the
 * picture, and the parts about the track that its owner placed. It shows only what the server sent; with nothing to show and
 * `when_idle: hide` it draws nothing at all. The engine comes with `import()` (`lib/viz-app/overlay/runtime.ts`).
 */
import { useEffect, useRef, useState, type CSSProperties } from "react";
import type { OverlayElement, OverlayOptions } from "@/lib/viz-app/displays/types";
import { FONT_STACKS, lyricsAt, progressOf, textColor, withOpacity } from "@/lib/viz-app/overlay/layout";
import type { OverlayRun, OverlayView } from "@/lib/viz-app/overlay/runtime";
import { cn } from "@/lib/utils";

export interface OverlaySurfaceProps {
  token: string;
  /** Options not saved yet (the builder's preview). */
  preview?: OverlayOptions | null;
  onView?(view: OverlayView): void;
  className?: string;
}

export function OverlaySurface({ token, preview = null, onView, className }: OverlaySurfaceProps) {
  const [view, setView] = useState<OverlayView | null>(null);
  const [run, setRun] = useState<OverlayRun | null>(null);
  const told = useRef(onView);
  const first = useRef(preview);
  useEffect(() => {
    told.current = onView;
    first.current = preview;
  });

  useEffect(() => {
    let cancelled = false;
    let started: OverlayRun | null = null;
    void import("@/lib/viz-app/overlay/runtime").then(
      (m) => {
        if (cancelled) return;
        started = m.startOverlay(token, {
          onView: (next) => {
            setView(next);
            told.current?.(next);
          },
        });
        if (first.current) started.preview(first.current);
        setRun(started);
      },
      () => undefined,
    );
    return () => {
      cancelled = true;
      started?.stop();
      setRun(null);
    };
  }, [token]);

  useEffect(() => {
    run?.preview(preview);
  }, [run, preview]);

  // OBS says when the source is hidden: nothing is drawn meanwhile.
  useEffect(() => {
    if (!run) return;
    const changed = (event: Event) => run.visible((event as CustomEvent<{ visible?: boolean }>).detail?.visible !== false);
    window.addEventListener("obsSourceVisibleChanged", changed);
    return () => window.removeEventListener("obsSourceVisibleChanged", changed);
  }, [run]);

  const options = view?.options;
  const idle = !view?.state;
  const hidden = !view || view.phase !== "ready" || !options || (idle && options.when_idle === "hide");
  const parts = hidden ? [] : options.elements.filter((e) => e.visible && (!idle || e.kind === "visual"));
  const visual = parts.find((e) => e.kind === "visual") ?? null;

  return (
    <div
      className={cn("absolute inset-0 overflow-hidden", className)}
      style={{ background: !hidden && !options.transparent ? options.background : "transparent", fontFamily: options ? FONT_STACKS[options.font] : undefined }}
      data-testid="overlay-surface"
      data-phase={view?.phase ?? "loading"}
    >
      {run && view &&
        parts.map((element) =>
          element === visual ? <VisualPart key={element.id} element={element} run={run} /> : element.kind === "visual" ? null : <Part key={element.id} element={element} view={view} run={run} />,
        )}
    </div>
  );
}

function box(element: OverlayElement): CSSProperties {
  return {
    position: "absolute",
    left: `${element.x}%`,
    top: `${element.y}%`,
    width: `${element.width}%`,
    height: `${element.height}%`,
    opacity: element.opacity,
    containerType: "size",
  };
}

function VisualPart({ element, run }: { element: OverlayElement; run: OverlayRun }) {
  const [node, setNode] = useState<HTMLDivElement | null>(null);
  useEffect(() => {
    run.mount(node);
    return () => run.mount(null);
  }, [run, node]);
  return <div ref={setNode} aria-hidden style={{ ...box(element), borderRadius: `calc(${element.style.radius} * 1cqmin)`, overflow: "hidden" }} />;
}

/** The player's position, read a few times a second while something needs it. */
function usePosition(view: OverlayView, on: boolean): number {
  const [position, setPosition] = useState(() => view.position());
  useEffect(() => {
    if (!on) return;
    const timer = setInterval(() => setPosition(view.position()), 200);
    return () => clearInterval(timer);
  }, [view, on]);
  return position;
}

function Part({ element, view, run }: { element: OverlayElement; view: OverlayView; run: OverlayRun }) {
  const { style } = element;
  const color = textColor(style, view.colors);
  const ground: CSSProperties = {
    ...box(element),
    background: withOpacity(style.background, style.background_opacity),
    borderRadius: `calc(${style.radius} * 1cqmin)`,
    color,
    textAlign: style.align,
  };
  const enter = style.animation === "fade" ? "animate-in fade-in duration-700 motion-reduce:animate-none" : style.animation === "slide" ? "animate-in fade-in slide-in-from-bottom-4 duration-700 motion-reduce:animate-none" : "";
  const show = view.options!.show;
  const track = view.track;

  if (element.kind === "artwork") {
    if (!show.artwork || !view.artwork) return null;
    return (
      <div style={{ ...ground, overflow: "hidden" }}>
        {/* eslint-disable-next-line @next/next/no-img-element -- a blob of this page, not an address Next could optimize */}
        <img key={view.artwork} src={view.artwork} alt="" className={cn("size-full object-cover", enter)} />
      </div>
    );
  }
  if (element.kind === "track") {
    if (!track) return null;
    const artist = show.artist ? (track.artists ?? []).join(", ") : "";
    const lines = [show.title ? track.title : null, artist || null, show.album ? track.album : null].filter((x): x is string => Boolean(x));
    if (!lines.length) return null;
    return (
      <div style={{ ...ground, padding: "0 3cqh", display: "flex", flexDirection: "column", justifyContent: "center", textShadow: style.background_opacity < 0.4 ? "0 1px 3px rgb(0 0 0 / 0.55)" : undefined }}>
        <div key={track.key} className={enter}>
          {lines.map((line, i) => (
            <p key={i} className="truncate leading-tight" style={{ fontSize: `calc(${(i === 0 ? 34 : 24) * style.size} * 1cqh)`, fontWeight: i === 0 ? 650 : 450, opacity: i === 0 ? 1 : 0.85 }}>
              {line}
            </p>
          ))}
        </div>
      </div>
    );
  }
  if (element.kind === "progress") return show.progress && view.state ? <Progress element={element} view={view} ground={ground} color={color} /> : null;
  if (element.kind === "lyrics") return show.lyrics && view.lyrics ? <Lyrics element={element} view={view} ground={ground} /> : null;
  if (element.kind === "spectrum") return <Spectrum element={element} run={run} ground={ground} color={color} />;
  return null;
}

function Progress({ view, ground, color }: { element: OverlayElement; view: OverlayView; ground: CSSProperties; color: string }) {
  const position = usePosition(view, Boolean(view.state?.playing));
  const share = progressOf(position, view.state?.duration ?? 0);
  return (
    <div style={{ ...ground, background: ground.background ?? "rgb(255 255 255 / 0.25)", overflow: "hidden" }}>
      <div style={{ width: `${share * 100}%`, height: "100%", background: color, transition: "width 200ms linear" }} />
    </div>
  );
}

function Lyrics({ element, view, ground }: { element: OverlayElement; view: OverlayView; ground: CSSProperties }) {
  const lyrics = view.lyrics!;
  const position = usePosition(view, Boolean(view.state?.playing) && lyrics.synced);
  const now = position * 1000;
  const at = lyricsAt(lyrics, now);
  const size = element.style.size;
  const credit = lyrics.source === "lrcred" ? "Lyrics: lrc.red" : lyrics.source?.startsWith("lrclib") ? "Lyrics: LRCLIB" : null;
  const shadow = element.style.background_opacity < 0.4 ? "0 1px 3px rgb(0 0 0 / 0.6)" : undefined;
  const line = (text: string | undefined, big: boolean) =>
    text ? (
      <p className="leading-snug" style={{ fontSize: `calc(${(big ? 26 : 18) * size} * 1cqh)`, opacity: big ? 1 : 0.6 }}>
        {text}
      </p>
    ) : null;
  let body: React.ReactNode;
  if (!lyrics.synced) body = null; // unsynced lyrics can't follow the song: nothing rather than a wall of text
  else if (element.style.lyrics === "scroll")
    body = (
      <>
        {line(at.previous?.text, false)}
        {line(at.current?.text, true)}
        {line(at.next?.text, false)}
      </>
    );
  else if (element.style.lyrics === "words" && at.current?.words.length)
    body = (
      <p className="leading-snug" style={{ fontSize: `calc(${26 * size} * 1cqh)` }}>
        {at.current.words.map((word, i) => (
          <span key={i} style={{ opacity: now - lyrics.offset_ms >= word.time_ms ? 1 : 0.45, transition: "opacity 120ms linear" }}>
            {word.text}
          </span>
        ))}
      </p>
    );
  else body = line(at.current?.text, true);
  return (
    <div style={{ ...ground, padding: "2cqh 3cqh", display: "flex", flexDirection: "column", justifyContent: "center", textShadow: shadow }}>
      {body}
      {credit && <p style={{ fontSize: "max(10px, 9cqh)", opacity: 0.6, marginTop: "1cqh" }}>{credit}</p>}
    </div>
  );
}

function Spectrum({ run, ground, color }: { element: OverlayElement; run: OverlayRun; ground: CSSProperties; color: string }) {
  const [canvas, setCanvas] = useState<HTMLCanvasElement | null>(null);
  const tint = useRef(color);
  useEffect(() => {
    tint.current = color;
  });
  useEffect(() => (canvas ? run.spectrum(canvas, () => tint.current) : undefined), [run, canvas]);
  return (
    <div style={ground} aria-hidden>
      <canvas ref={setCanvas} className="block size-full" />
    </div>
  );
}
