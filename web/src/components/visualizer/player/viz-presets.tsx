"use client";

/**
 * Sonara Visualizer (Phase 44): choosing a preset in the player: a list with stills (the view's "Presets" menu) or a strip
 * (immersive). Both are virtualized and load more as they scroll. Categories the person switched off aren't in it.
 */
import { useVirtualizer } from "@tanstack/react-virtual";
import { Check, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useRef } from "react";
import { ErrorState } from "@/components/ui/states";
import { cn } from "@/lib/utils";
import { VIZ_HOME, vizBuilt } from "@/lib/viz-app/nav";
import { chooseVizPreset, useVizPlayer } from "@/lib/viz-app/player";
import type { VizPreset } from "@/lib/viz-app/types";
import { usePresets } from "@/lib/viz-app/use-visualizer";
import { PresetPicture } from "../preset-picture";

/** The first page of the person's presets (the same list the session goes through for "next"). */
export const PLAYER_PRESETS = { limit: 100 } as const;

export function usePlayerPresets() {
  const query = usePresets(PLAYER_PRESETS);
  const items = useMemo(() => query.data?.pages.flatMap((p) => p.items) ?? [], [query.data]);
  return { query, items };
}

function Note({ preset, blocked, dark }: { preset: VizPreset; blocked: boolean; dark?: boolean }) {
  const notes = [blocked && "Stopped often here", preset.flashing === "strong" && "Strong flashing", preset.flashing === "mild" && "Some flashing"].filter(Boolean);
  if (!notes.length) return null;
  return (
    <span className={cn("flex min-w-0 items-center gap-1 text-xs", dark ? "text-white/75" : "text-muted-foreground")}>
      {(blocked || preset.flashing === "strong") && <TriangleAlert aria-hidden className="size-3 shrink-0" />}
      <span className="truncate">{notes.join(" · ")}</span>
    </span>
  );
}

/** The view's menu: a list, the one on screen marked. */
export function VizPresetList({ onPicked, className }: { onPicked?: () => void; className?: string }) {
  const { query, items } = usePlayerPresets();
  const current = useVizPlayer((s) => (s.module ? null : (s.shown?.ref ?? null)));
  const blocked = useVizPlayer((s) => s.blocked);
  const scroller = useRef<HTMLDivElement>(null);
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual is used as documented
  const rows = useVirtualizer({ count: items.length, getScrollElement: () => scroller.current, estimateSize: () => 56, overscan: 6, initialRect: { width: 300, height: 320 } });
  const last = rows.getVirtualItems().at(-1)?.index ?? 0;
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = query;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage && last >= items.length - 4) void fetchNextPage();
  }, [last, items.length, hasNextPage, isFetchingNextPage, fetchNextPage]);

  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load the presets" onRetry={() => void query.refetch()} />;
  return (
    <div className={cn("grid gap-2", className)}>
      <div ref={scroller} className="scrollbar-thin max-h-80 overflow-y-auto overscroll-contain" role="list" aria-label="Presets" aria-busy={query.isPending || undefined}>
        {query.isPending && <p className="px-2 py-3 text-sm text-muted-foreground">Loading presets…</p>}
        <div className="relative w-full" style={{ height: rows.getTotalSize() }}>
          {rows.getVirtualItems().map((row) => {
            const preset = items[row.index];
            const on = preset.ref === current;
            return (
              <div key={preset.ref} role="listitem" className="absolute inset-x-0" style={{ top: row.start, height: row.size }}>
                <button
                  type="button"
                  aria-current={on || undefined}
                  onClick={() => {
                    void chooseVizPreset(preset.ref);
                    onPicked?.();
                  }}
                  className={cn("flex h-full w-full items-center gap-3 rounded-md px-2 text-left outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset", on && "bg-accent/60")}
                  data-testid="viz-preset-option"
                >
                  <PresetPicture url={preset.preview_url} sizes="72px" className="w-[4.5rem] rounded-md" />
                  <span className="grid min-w-0 flex-1">
                    <span className="truncate text-sm font-medium">{preset.name}</span>
                    <Note preset={preset} blocked={blocked.includes(preset.ref)} />
                  </span>
                  {on && <Check aria-label="On screen" className="size-4 shrink-0 text-brand-text" />}
                </button>
              </div>
            );
          })}
        </div>
      </div>
      {vizBuilt("presets") && (
        <Link href={VIZ_HOME} onClick={onPicked} className="justify-self-start rounded-sm px-2 text-sm text-brand-text underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
          All presets
        </Link>
      )}
    </div>
  );
}

/** Immersive's strip: stills side by side over the picture. */
export function VizPresetStrip({ className }: { className?: string }) {
  const { query, items } = usePlayerPresets();
  const current = useVizPlayer((s) => (s.module ? null : (s.shown?.ref ?? null)));
  const blocked = useVizPlayer((s) => s.blocked);
  const scroller = useRef<HTMLDivElement>(null);
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual is used as documented
  const cells = useVirtualizer({ horizontal: true, count: items.length, getScrollElement: () => scroller.current, estimateSize: () => 168, overscan: 4, initialRect: { width: 900, height: 140 } });
  const last = cells.getVirtualItems().at(-1)?.index ?? 0;
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = query;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage && last >= items.length - 3) void fetchNextPage();
  }, [last, items.length, hasNextPage, isFetchingNextPage, fetchNextPage]);
  // The one on screen is in view when the strip opens.
  const at = items.findIndex((p) => p.ref === current);
  useEffect(() => {
    if (at >= 0) cells.scrollToIndex(at, { align: "center" });
    // Only when it opens or the list arrives, not while somebody scrolls.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items.length > 0]);

  if (query.isError) return <p className="text-sm text-white/80">The presets couldn’t be loaded.</p>;
  return (
    <div ref={scroller} className={cn("scrollbar-thin overflow-x-auto overscroll-contain", className)} role="list" aria-label="Presets">
      <div className="relative h-[7.5rem] min-[1920px]:h-[10rem]" style={{ width: cells.getTotalSize() }}>
        {cells.getVirtualItems().map((cell) => {
          const preset = items[cell.index];
          const on = preset.ref === current;
          return (
            <div key={preset.ref} role="listitem" className="absolute inset-y-0 pr-2" style={{ left: cell.start, width: cell.size }}>
              <button
                type="button"
                aria-current={on || undefined}
                onClick={() => void chooseVizPreset(preset.ref)}
                className={cn("grid h-full w-full content-start gap-1 rounded-lg p-1 text-left text-white outline-none transition-colors hover:bg-white/10 focus-visible:ring-2 focus-visible:ring-white", on && "bg-white/15 ring-1 ring-white/60")}
                data-testid="viz-strip-option"
              >
                <PresetPicture url={preset.preview_url} sizes="160px" className="w-full rounded-md" />
                <span className="truncate text-xs font-medium min-[1920px]:text-sm">{preset.name}</span>
                <Note preset={preset} blocked={blocked.includes(preset.ref)} dark />
              </button>
            </div>
          );
        })}
      </div>
    </div>
  );
}
