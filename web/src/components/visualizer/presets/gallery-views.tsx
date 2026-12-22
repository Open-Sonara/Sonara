"use client";

/**
 * Sonara Visualizer (Phase 44), U2: how the gallery lays presets out. Rows to browse (what was used last, favorites,
 * one's own, what others share), each with "Show all"; all presets with their kinds; and one grid of what fits a search or
 * a filter. Long grids are drawn only where they're on screen.
 */
import { useVirtualizer } from "@tanstack/react-virtual";
import { useLayoutEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { ScrollRow } from "@/components/ui/scroll-row";
import { Skeleton } from "@/components/ui/skeleton";
import { type GalleryFilters, type KindCount, SHELF_SIZE, type Shelf } from "@/lib/viz-app/center/gallery";
import type { GalleryPreset } from "@/lib/viz-app/center/types";
import { PresetCard } from "./preset-card";

/** While the presets load: the shape of a few cards, so the page doesn't jump when they come. */
export function CardsSkeleton({ count = 6 }: { count?: number }) {
  return (
    <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,13rem),1fr))] gap-x-4 gap-y-6" aria-hidden>
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="grid content-start gap-2">
          <Skeleton className="aspect-video w-full rounded-lg" />
          <Skeleton className="h-4 w-2/3" />
          <Skeleton className="h-3 w-1/2" />
        </div>
      ))}
    </div>
  );
}

export function Shelves({ rows, onShowAll }: { rows: Shelf[]; onShowAll: (filters: Partial<GalleryFilters>) => void }) {
  return (
    <div className="grid min-w-0 gap-8" data-testid="viz-shelves">
      {rows.map((row) => (
        <section key={row.key} aria-labelledby={`viz-shelf-${row.key}`} className="grid min-w-0 gap-3" data-testid="viz-shelf" data-shelf={row.key}>
          <div className="flex items-end justify-between gap-3">
            <div className="grid min-w-0 gap-0.5">
              <h3 id={`viz-shelf-${row.key}`} className="text-base font-semibold tracking-tight">
                {row.title}
              </h3>
              {row.description && <p className="truncate text-sm text-muted-foreground">{row.description}</p>}
            </div>
            {row.presets.length > SHELF_SIZE && (
              <Button variant="ghost" size="sm" className="shrink-0" onClick={() => onShowAll(row.all)} aria-label={`Show all ${row.presets.length}: ${row.title}`}>
                Show all
              </Button>
            )}
          </div>
          <ScrollRow label={row.title} buttonsAt="top-[calc((min(16rem,70vw)*9/16)/2)]">
            {row.presets.slice(0, SHELF_SIZE).map((preset) => (
              <li key={preset.ref} className="w-[min(16rem,70vw)] shrink-0 snap-start">
                <PresetCard preset={preset} level={4} sizes="16rem" showCategory />
              </li>
            ))}
          </ScrollRow>
        </section>
      ))}
    </div>
  );
}

const GRID = "grid gap-x-4 gap-y-6";
/** Below this many it's drawn whole. */
const VIRTUAL_FROM = 48;

/** Two side by side from a phone's width on (browsing wants to see several at once), one only on the narrowest. */
function columnsFor(width: number): number {
  if (width < 340) return 1;
  if (width < 640) return 2;
  if (width < 1000) return 3;
  return 4;
}

const scrollParent = () => document.getElementById("main");

/** The presets that fit, as a grid; long lists are drawn row by row as they come on screen. */
export function ResultsGrid({ presets, label }: { presets: GalleryPreset[]; label: string }) {
  const listRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [scrollMargin, setScrollMargin] = useState(0);
  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const measure = () => {
      setWidth(list.clientWidth);
      const main = scrollParent();
      if (main) setScrollMargin(list.getBoundingClientRect().top - main.getBoundingClientRect().top + main.scrollTop);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(list);
    return () => observer.disconnect();
  }, []);
  const columns = columnsFor(width || 1000);
  const rowCount = Math.ceil(presets.length / columns);
  const cardWidth = width ? (width - (columns - 1) * 16) / columns : 240;
  const virtual = presets.length >= VIRTUAL_FROM && width > 0 && scrollParent() !== null;
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual is used as documented
  const virtualizer = useVirtualizer({
    count: virtual ? rowCount : 0,
    getScrollElement: scrollParent,
    estimateSize: () => Math.round((cardWidth * 9) / 16) + 96,
    overscan: 3,
    scrollMargin,
  });
  const style = { gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` };
  if (!virtual) {
    return (
      <div ref={listRef} className="min-w-0">
        <ul className={GRID} style={style} aria-label={label} data-testid="viz-presets">
          {presets.map((preset) => (
            <li key={preset.ref} className="min-w-0">
              <PresetCard preset={preset} showCategory />
            </li>
          ))}
        </ul>
      </div>
    );
  }
  const items = virtualizer.getVirtualItems();
  return (
    <div ref={listRef} className="min-w-0">
      <ul aria-label={label} className="relative min-w-0" style={{ height: virtualizer.getTotalSize() }} data-testid="viz-presets">
        {items.map((row) => (
          <li
            key={row.key}
            data-index={row.index}
            ref={virtualizer.measureElement}
            className="absolute top-0 left-0 w-full pb-6"
            style={{ transform: `translateY(${row.start - virtualizer.options.scrollMargin}px)` }}
          >
            <ul className={GRID} style={style}>
              {presets.slice(row.index * columns, row.index * columns + columns).map((preset) => (
                <li key={preset.ref} className="min-w-0">
                  <PresetCard preset={preset} showCategory />
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Every preset, with the kinds there are to narrow it down to one. */
export function AllPresets({ presets, kinds, onKind }: { presets: GalleryPreset[]; kinds: KindCount[]; onKind: (id: string) => void }) {
  return (
    <section aria-labelledby="viz-all-presets" className="grid min-w-0 gap-3">
      <h3 id="viz-all-presets" className="text-base font-semibold tracking-tight">
        All presets
      </h3>
      {kinds.length > 1 && (
        <ul className="scrollbar-none -mx-1 flex min-w-0 gap-2 overflow-x-auto px-1 pb-1 lg:flex-wrap" aria-label="Kinds of presets">
          {kinds.map((kind) => (
            <li key={kind.id} className="shrink-0">
              <Button variant="outline" size="sm" className="rounded-full" onClick={() => onKind(kind.id)} title={kind.description || undefined}>
                {kind.label}
                <span className="text-muted-foreground tabular-nums">
                  <span className="sr-only">: </span>
                  {kind.count}
                </span>
              </Button>
            </li>
          ))}
        </ul>
      )}
      <ResultsGrid presets={presets} label="All presets" />
    </section>
  );
}
