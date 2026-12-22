"use client";

import { ChevronLeft, ChevronRight, LayoutGrid, Pause, Play, Rows3 } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent, type MouseEvent, type ReactNode, type TouchEvent } from "react";
import { Button } from "@/components/ui/button";
import { slideTitle, type StorySlide } from "@/lib/rewind/rewind";
import { cn } from "@/lib/utils";
import { type CardReport, SlideContent } from "./cards";

const AUTOPLAY_MS = 7_000;

/**
 * The Rewind story: one card at a time, advanced by tapping, swiping, the arrow keys or the buttons.
 * Nothing moves on its own unless the listener presses Play (and Pause stops it); animations follow
 * `prefers-reduced-motion`. "See all cards" shows the whole story as a list. `extra`: more controls beside them (Phase 44:
 * "Play as visuals").
 */
export function Story({ slides, report, title, extra }: { slides: StorySlide[]; report: CardReport; title: string; extra?: ReactNode }) {
  const [index, setIndex] = useState(0);
  const [direction, setDirection] = useState<1 | -1>(1);
  const [playing, setPlaying] = useState(false);
  const [all, setAll] = useState(false);
  const touchX = useRef<number | null>(null);
  const swiped = useRef(false);
  const baseId = useId();
  const count = slides.length;
  const current = slides[Math.min(index, count - 1)];

  const go = (next: number) => {
    const clamped = Math.max(0, Math.min(count - 1, next));
    if (clamped === index) return;
    setDirection(clamped > index ? 1 : -1);
    setIndex(clamped);
  };

  useEffect(() => {
    if (!playing) return;
    const timer = window.setTimeout(() => {
      if (index >= count - 1) setPlaying(false);
      else {
        setDirection(1);
        setIndex((i) => i + 1);
      }
    }, AUTOPLAY_MS);
    return () => window.clearTimeout(timer);
  }, [playing, index, count]);

  if (!current) return null;

  const onKeyDown = (e: KeyboardEvent) => {
    if ((e.target as HTMLElement).closest("input, textarea, select")) return;
    if (e.key === "ArrowRight") go(index + 1);
    else if (e.key === "ArrowLeft") go(index - 1);
    else if (e.key === "Home") go(0);
    else if (e.key === "End") go(count - 1);
    else return;
    e.preventDefault();
  };

  /** Tapping the card: the left third goes back, the rest forward (links and buttons keep working). */
  const onStageClick = (e: MouseEvent<HTMLDivElement>) => {
    if (swiped.current) {
      swiped.current = false;
      return;
    }
    if ((e.target as HTMLElement).closest("a, button, input, label")) return;
    const rect = e.currentTarget.getBoundingClientRect();
    go(e.clientX - rect.left < rect.width / 3 ? index - 1 : index + 1);
  };
  const onTouchStart = (e: TouchEvent) => {
    touchX.current = e.touches[0]?.clientX ?? null;
  };
  const onTouchEnd = (e: TouchEvent) => {
    const start = touchX.current;
    touchX.current = null;
    const end = e.changedTouches[0]?.clientX;
    if (start === null || end === undefined) return;
    const dx = end - start;
    if (Math.abs(dx) > 50) {
      swiped.current = true;
      go(dx < 0 ? index + 1 : index - 1);
    }
  };

  if (all) {
    return (
      <section aria-label={`${title}: every card`} className="grid min-w-0 gap-4" data-testid="rewind-story-all">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-sm text-muted-foreground">{count} cards</p>
          <Button variant="outline" size="sm" onClick={() => setAll(false)}>
            <Rows3 aria-hidden /> One at a time
          </Button>
        </div>
        <ol className="grid gap-4 md:grid-cols-2">
          {slides.map((slide, i) => (
            <li key={i} className="min-w-0 rounded-3xl border bg-card p-5 md:p-6" data-testid="rewind-card">
              <SlideContent slide={slide} report={report} />
            </li>
          ))}
        </ol>
      </section>
    );
  }

  return (
    <section aria-roledescription="carousel" aria-label={title} className="grid min-w-0 gap-3" onKeyDown={onKeyDown} data-testid="rewind-story">
      <ol className="flex flex-wrap items-center gap-0.5" aria-label="Cards">
        {slides.map((slide, i) => (
          <li key={i}>
            <button
              type="button"
              onClick={() => go(i)}
              aria-label={`Card ${i + 1}: ${slideTitle(slide)}`}
              aria-current={i === index ? "step" : undefined}
              className="group grid size-6 place-items-center rounded-full outline-none focus-visible:ring-2 focus-visible:ring-ring"
              data-testid="rewind-dot"
            >
              <span
                aria-hidden
                className={cn(
                  "block h-1.5 rounded-full transition-all motion-reduce:transition-none",
                  i === index ? "w-4 bg-brand" : i < index ? "w-1.5 bg-foreground/60" : "w-1.5 bg-foreground/25 group-hover:bg-foreground/50",
                )}
              />
            </button>
          </li>
        ))}
      </ol>
      <div
        role="group"
        aria-roledescription="slide"
        aria-labelledby={`${baseId}-heading`}
        aria-describedby={`${baseId}-position`}
        // Focusable so the arrow keys, Home and End work from the card itself.
        tabIndex={0}
        className="relative min-h-[26rem] min-w-0 cursor-pointer overflow-hidden rounded-3xl border bg-card p-5 outline-none select-none focus-visible:ring-2 focus-visible:ring-ring md:p-8"
        onClick={onStageClick}
        onTouchStart={onTouchStart}
        onTouchEnd={onTouchEnd}
        data-testid="rewind-slide"
      >
        <div aria-hidden className="pointer-events-none absolute inset-0 bg-[radial-gradient(circle_at_85%_0%,color-mix(in_oklab,var(--brand)_28%,transparent),transparent_60%)]" />
        <div
          key={index}
          className={cn(
            "relative cursor-auto",
            "motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-300",
            direction === 1 ? "motion-safe:slide-in-from-right-6" : "motion-safe:slide-in-from-left-6",
          )}
        >
          <SlideContent slide={current} report={report} headingId={`${baseId}-heading`} />
        </div>
        <p id={`${baseId}-position`} className="sr-only">
          Card {index + 1} of {count}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="icon" onClick={() => go(index - 1)} disabled={index === 0} aria-label="Previous card" data-testid="rewind-prev">
          <ChevronLeft aria-hidden />
        </Button>
        <Button
          variant="outline"
          size="icon"
          onClick={() => setPlaying((p) => !p)}
          aria-label={playing ? "Pause the story" : "Play the story (a new card every 7 seconds)"}
          aria-pressed={playing}
          disabled={!playing && index >= count - 1}
          data-testid="rewind-play"
        >
          {playing ? <Pause aria-hidden /> : <Play aria-hidden />}
        </Button>
        <Button variant="outline" size="icon" onClick={() => go(index + 1)} disabled={index >= count - 1} aria-label="Next card" data-testid="rewind-next">
          <ChevronRight aria-hidden />
        </Button>
        <span className="text-sm text-muted-foreground tabular-nums" aria-hidden>
          {index + 1} / {count}
        </span>
        <div className="ml-auto flex flex-wrap items-center gap-1">
          {extra}
          <Button variant="ghost" size="sm" onClick={() => setAll(true)} data-testid="rewind-show-all">
            <LayoutGrid aria-hidden /> See all cards
          </Button>
        </div>
      </div>
      {/* Announces the new card when you move (not while it plays on its own). */}
      <p className="sr-only" aria-live={playing ? "off" : "polite"} aria-atomic="true">
        Card {index + 1} of {count}: {slideTitle(current)}
      </p>
    </section>
  );
}
