"use client";

import { ChevronLeft, ChevronRight } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/**
 * A horizontal row of cards with back and forward buttons at its ends instead of a scrollbar. Touch, trackpads,
 * Shift+wheel and keyboard focus still scroll it; each button pages by most of the visible width. A button shows
 * only while there's more in its direction. `buttonsAt` places the buttons vertically (default: the row's middle),
 * e.g. on the middle of the cards' artwork.
 */
export function ScrollRow({
  label,
  children,
  className,
  buttonsAt = "top-1/2",
}: {
  label: string;
  children: ReactNode;
  className?: string;
  buttonsAt?: string;
}) {
  const ref = useRef<HTMLUListElement>(null);
  const [more, setMore] = useState({ back: false, forward: false });

  const update = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const max = el.scrollWidth - el.clientWidth;
    setMore({ back: el.scrollLeft > 1, forward: el.scrollLeft < max - 1 });
  }, []);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, [update, children]);

  const page = (direction: 1 | -1) => {
    const el = ref.current;
    if (!el) return;
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    el.scrollBy({ left: direction * Math.max(160, el.clientWidth * 0.8), behavior: reduce ? "auto" : "smooth" });
  };

  const button = "absolute z-10 hidden -translate-y-1/2 rounded-full shadow-md sm:inline-flex";
  return (
    <div className="relative min-w-0">
      <ul ref={ref} onScroll={update} aria-label={label} className={cn("scrollbar-none -mx-1 flex min-w-0 snap-x gap-4 overflow-x-auto px-1", className)}>
        {children}
      </ul>
      {more.back && (
        <Button variant="secondary" size="icon-lg" className={cn(button, "-left-3", buttonsAt)} aria-label={`Back: ${label}`} onClick={() => page(-1)}>
          <ChevronLeft aria-hidden />
        </Button>
      )}
      {more.forward && (
        <Button variant="secondary" size="icon-lg" className={cn(button, "-right-3", buttonsAt)} aria-label={`Forward: ${label}`} onClick={() => page(1)}>
          <ChevronRight aria-hidden />
        </Button>
      )}
    </div>
  );
}
