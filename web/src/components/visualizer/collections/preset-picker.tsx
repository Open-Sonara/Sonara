"use client";

/**
 * Sonara Visualizer (Phase 44), U2: choosing presets (for a collection, or a rule's "then"): a search over all presets one
 * can see, with their stills and marks. Long lists are drawn only where they're on screen.
 */
import { useVirtualizer } from "@tanstack/react-virtual";
import { Search } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { cn } from "@/lib/utils";
import { matches, NO_FILTERS, presetByline, presetMarks } from "@/lib/viz-app/center/gallery";
import { useGallery } from "@/lib/viz-app/center/hooks";
import type { GalleryPreset } from "@/lib/viz-app/center/types";
import type { PresetRef } from "@/lib/viz-app/types";
import { useVizCapabilities } from "@/lib/viz-app/use-visualizer";
import { PresetPicture } from "../preset-picture";

const ROW = 60;

export function PresetPicker({
  open,
  onOpenChange,
  title,
  description,
  multiple,
  exclude,
  onPick,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  multiple: boolean;
  /** Already chosen: shown as such, not offered again. */
  exclude?: ReadonlySet<PresetRef>;
  onPick: (refs: PresetRef[]) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {open && (
        <DialogContent className="grid max-h-[calc(100dvh-2rem)] grid-rows-[auto_auto_minmax(0,1fr)_auto] sm:max-w-lg" data-testid="viz-preset-picker">
          <Body title={title} description={description} multiple={multiple} exclude={exclude} onPick={(refs) => (onPick(refs), onOpenChange(false))} />
        </DialogContent>
      )}
    </Dialog>
  );
}

function Body({ title, description, multiple, exclude, onPick }: { title: string; description?: string; multiple: boolean; exclude?: ReadonlySet<PresetRef>; onPick: (refs: PresetRef[]) => void }) {
  const list = useGallery();
  const categories = useVizCapabilities().data?.categories;
  const [q, setQ] = useState("");
  const [chosen, setChosen] = useState<PresetRef[]>([]);
  const scroller = useRef<HTMLDivElement>(null);
  const label = (id: string) => categories?.find((c) => c.id === id)?.label ?? id;
  const found = useMemo(() => (list.data?.items ?? []).filter((p) => matches(p, { ...NO_FILTERS, q }, label)), [list.data, q, categories]); // eslint-disable-line react-hooks/exhaustive-deps
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual is used as documented
  const virtualizer = useVirtualizer({ count: found.length, getScrollElement: () => scroller.current, estimateSize: () => ROW, overscan: 8 });
  const items = virtualizer.getVirtualItems();
  const rows = items.length ? items : found.slice(0, 40).map((_, index) => ({ index, key: found[index].ref, start: index * ROW }));
  const toggle = (preset: GalleryPreset) => {
    if (!multiple) return onPick([preset.ref]);
    setChosen((all) => (all.includes(preset.ref) ? all.filter((r) => r !== preset.ref) : [...all, preset.ref]));
  };
  return (
    <>
      <DialogHeader className="pr-8">
        <DialogTitle>{title}</DialogTitle>
        {description && <DialogDescription>{description}</DialogDescription>}
      </DialogHeader>
      <div className="relative">
        <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input type="search" aria-label="Search presets" placeholder="Search presets" value={q} onChange={(e) => setQ(e.target.value.slice(0, 100))} className="pl-8" autoComplete="off" />
      </div>
      <div ref={scroller} className="min-h-40 overflow-y-auto" style={{ maxHeight: "min(28rem, 60dvh)" }}>
        {list.isPending ? (
          <LoadingRegion label="Loading the presets">
            <ListSkeleton rows={4} />
          </LoadingRegion>
        ) : !list.data ? (
          <ErrorState error={list.error} title="Couldn’t load the presets" onRetry={() => void list.refetch()} />
        ) : !found.length ? (
          <p className="py-6 text-center text-sm text-muted-foreground">No preset fits “{q.trim()}”.</p>
        ) : (
          <ul aria-label="Presets" className="relative" style={{ height: items.length ? virtualizer.getTotalSize() : undefined }}>
            {rows.map((row) => {
              const preset = found[row.index];
              const had = exclude?.has(preset.ref) ?? false;
              const on = chosen.includes(preset.ref);
              const marks = presetMarks(preset).map((m) => m.label).join(" · ");
              return (
                <li key={preset.ref} className={cn(items.length && "absolute top-0 left-0 w-full")} style={items.length ? { transform: `translateY(${row.start}px)`, height: ROW } : { height: ROW }}>
                  <label className={cn("flex h-full cursor-pointer items-center gap-3 rounded-lg px-2 hover:bg-muted", had && "cursor-default hover:bg-transparent")}>
                    {multiple ? (
                      <Checkbox checked={had || on} disabled={had} onCheckedChange={() => toggle(preset)} aria-label={had ? `${preset.name}: in it already` : preset.name} />
                    ) : null}
                    <PresetPicture url={preset.preview_url} className="w-16 rounded-md" />
                    <span className="grid min-w-0 flex-1">
                      <span className={cn("truncate text-sm font-medium", had && "text-muted-foreground")}>{preset.name}</span>
                      <span className="truncate text-xs text-muted-foreground">{[had ? "In it already" : null, presetByline(preset), label(preset.category), marks].filter(Boolean).join(" · ")}</span>
                    </span>
                    {!multiple && (
                      <Button size="sm" variant="outline" onClick={() => toggle(preset)}>
                        Choose
                      </Button>
                    )}
                  </label>
                </li>
              );
            })}
          </ul>
        )}
      </div>
      {multiple && (
        <DialogFooter>
          <Button onClick={() => onPick(chosen)} disabled={!chosen.length} data-testid="viz-picker-add">
            {chosen.length > 1 ? `Add ${chosen.length}` : "Add"}
          </Button>
        </DialogFooter>
      )}
    </>
  );
}
