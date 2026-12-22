"use client";

/**
 * Sonara Visualizer (Phase 44): everything of a timeline as text, in time order: markers, keys of every track and the
 * proposals still open. For screen readers and phones (where the strip needs a wider screen, decisions §13), and beside the
 * strip when asked for; one entry opens at a time with the same exact fields. Long timelines are virtualized.
 */
import { useVirtualizer } from "@tanstack/react-virtual";
import { ChevronDown, ChevronRight } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { SelectField } from "@/components/ui/fields";
import { cn } from "@/lib/utils";
import { formatTime, type Selection, sameSelection } from "@/lib/viz-app/timelines/edit";
import type { Marker } from "@/lib/visualizer/scene/types";
import { type EntryContext, EntryForm } from "./entry-form";

interface Row {
  key: string;
  time: number;
  selection: Selection;
  what: string;
  detail: string;
  estimated: boolean;
}

const ROW_HEIGHT = 44;

export function EntryList({
  context,
  selection,
  markerLabel,
  laneName,
  valueText,
  confidence,
  className,
}: {
  context: EntryContext;
  selection: Selection | null;
  markerLabel(marker: Marker): string;
  laneName(trackId: string): string;
  valueText(trackId: string, value: number | string): string;
  confidence(proposal: Marker): number | undefined;
  className?: string;
}) {
  const { doc, proposals } = context;
  const [show, setShow] = useState("all");
  const rows = useMemo(() => {
    const out: Row[] = [];
    if (show === "all" || show === "markers")
      for (const m of doc.markers)
        out.push({ key: `m:${m.id}`, time: m.time, selection: { kind: "marker", id: m.id }, what: markerLabel(m), detail: m.label && m.label !== markerLabel(m) ? m.label : m.end !== undefined ? `until ${formatTime(m.end, 1)}` : "", estimated: m.basis === "estimated" });
    if (show === "all" || show === "proposals")
      for (const p of proposals) out.push({ key: `p:${p.id}`, time: p.time, selection: { kind: "proposal", id: p.id }, what: `Proposal: ${p.label}`, detail: p.end !== undefined ? `until ${formatTime(p.end, 1)}` : "", estimated: true });
    for (const t of doc.tracks) {
      if (show !== "all" && show !== `t:${t.id}`) continue;
      t.keys.forEach((k, index) => out.push({ key: `k:${t.id}:${index}`, time: k.time, selection: { kind: "key", track: t.id, index }, what: laneName(t.id), detail: `${valueText(t.id, k.value)}${t.enabled ? "" : " (track off)"}`, estimated: false }));
    }
    return out.sort((a, b) => a.time - b.time || a.key.localeCompare(b.key));
  }, [doc, proposals, show, markerLabel, laneName, valueText]);

  const scroller = useRef<HTMLDivElement>(null);
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual is used as documented
  const virtualizer = useVirtualizer({ count: rows.length, getScrollElement: () => scroller.current, estimateSize: () => ROW_HEIGHT, overscan: 8, getItemKey: (i) => rows[i]?.key ?? i });
  const items = virtualizer.getVirtualItems();
  const shown = items.length > 0 ? items : rows.map((_, index) => ({ index, key: rows[index].key, start: index * ROW_HEIGHT }));
  // What was chosen on the strip comes into view here.
  const chosen = rows.findIndex((r) => sameSelection(selection, r.selection));
  useEffect(() => {
    if (chosen >= 0) virtualizer.scrollToIndex(chosen, { align: "auto" });
  }, [chosen, virtualizer]);

  const options = [
    { value: "all", label: "Everything" },
    { value: "markers", label: "Markers" },
    ...(proposals.length ? [{ value: "proposals", label: "Proposals" }] : []),
    ...doc.tracks.map((t) => ({ value: `t:${t.id}`, label: laneName(t.id) })),
  ];

  return (
    <div className={cn("grid gap-2", className)} data-testid="viz-entry-list">
      <div className="flex flex-wrap items-center gap-2">
        <label className="text-sm text-muted-foreground" htmlFor="viz-entry-show">
          Show
        </label>
        <div className="w-52">
          <SelectField id="viz-entry-show" value={options.some((o) => o.value === show) ? show : "all"} onValueChange={setShow} options={options} />
        </div>
        <span className="text-xs text-muted-foreground">
          {rows.length === 1 ? "1 entry" : `${rows.length.toLocaleString()} entries`}
        </span>
      </div>
      {rows.length === 0 ? (
        <p className="rounded-xl border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">Nothing here yet. Add a marker or a track.</p>
      ) : (
        <div ref={scroller} className="max-h-[min(70vh,40rem)] overflow-y-auto rounded-xl border">
          <ul aria-label="Entries in time order" className="relative" style={{ height: items.length > 0 ? virtualizer.getTotalSize() : undefined }}>
            {shown.map((item) => {
              const row = rows[item.index];
              if (!row) return null;
              const open = sameSelection(selection, row.selection);
              return (
                <li
                  key={item.key}
                  data-index={item.index}
                  ref={items.length > 0 ? virtualizer.measureElement : undefined}
                  className={cn("border-b last:border-b-0", items.length > 0 && "absolute left-0 top-0 w-full")}
                  style={items.length > 0 ? { transform: `translateY(${item.start}px)` } : undefined}
                >
                  <button
                    type="button"
                    aria-expanded={open}
                    onClick={() => context.select(open ? null : row.selection)}
                    className={cn("flex min-h-11 w-full items-center gap-3 px-3 py-2 text-left text-sm outline-none hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset", open && "bg-accent/50")}
                    data-testid="viz-entry-row"
                  >
                    {open ? <ChevronDown aria-hidden className="size-4 shrink-0 text-muted-foreground" /> : <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />}
                    <span className="w-16 shrink-0 tabular-nums text-muted-foreground">{formatTime(row.time, 2)}</span>
                    <span className="min-w-0 flex-1">
                      <span className="font-medium">{row.what}</span>
                      {row.detail && <span className="text-muted-foreground"> · {row.detail}</span>}
                    </span>
                    {row.estimated && <span className="shrink-0 text-xs text-muted-foreground">Estimated</span>}
                  </button>
                  {open && <EntryForm selection={row.selection} context={context} confidence={confidence} className="border-t bg-muted/30 px-3 py-3" />}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}
