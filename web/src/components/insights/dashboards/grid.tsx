"use client";

/**
 * Sonara Insights (Phase 43, 58.35): the sections of a dashboard with their widgets, in up to four columns. While it's
 * edited, widgets are moved by their grip (mouse, finger, arrow keys) or the menu, and sized by their corner or the menu.
 */
import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { type CSSProperties, type KeyboardEvent, type PointerEvent, useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  copyWidget,
  moveSection,
  moveWidget,
  NAME_MAX,
  placeOf,
  removeSection,
  removeWidget,
  renameSection,
  resizeWidget,
  sizeOf,
  sizeText,
  stepWidget,
  widthsOnTwo,
} from "@/lib/insights/w4/dashboard";
import { type Drop, dropAt, type DropSection, pulledSize, scrollBy } from "@/lib/insights/w4/dropping";
import type { DashboardConfig, Widget } from "@/lib/insights/w4/types";
import type { PageFrame, WidgetAsk } from "@/lib/insights/w4/widget-answers";
import { cn } from "@/lib/utils";
import type { Behind } from "../behind/behind-sheet";
import { WidgetCard } from "./widget-card";

/** Four columns where there is room for them, one on a phone. */
export const GRID = "grid grid-cols-1 gap-4 @lg:grid-cols-2 @3xl:grid-cols-4";
/** As wide and high as it's sized, as far as there are columns. */
export const CELL = "relative flex min-w-0 flex-col rounded-2xl border bg-card p-4 md:p-5 @lg:[grid-column:span_var(--w2)] @lg:[grid-row:span_var(--h)] @3xl:[grid-column:span_var(--w4)] print:break-inside-avoid";

export const cellSpan = (widget: Pick<Widget, "size">, onTwo: number): CSSProperties => {
  const { w, h } = sizeOf(widget);
  return { "--w2": onTwo, "--w4": w, "--h": h } as CSSProperties;
};

export interface GridEditing {
  change: (edit: (config: DashboardConfig) => DashboardConfig) => void;
  onEdit: (widget: Widget) => void;
  onAdd: (section: number) => void;
  onRemoved: (widget: Widget, title: string) => void;
  problems: ReadonlyMap<string, string>;
}

const scroller = (node: Element | null): HTMLElement => {
  for (let at = node?.parentElement; at; at = at.parentElement) if (/(auto|scroll)/.test(getComputedStyle(at).overflowY) && at.scrollHeight > at.clientHeight) return at;
  return document.documentElement;
};
const focusGrip = (root: HTMLElement | null, id: string) => requestAnimationFrame(() => root?.querySelector<HTMLElement>(`[data-grip="${CSS.escape(id)}"]`)?.focus());

export function DashboardGrid({
  config,
  dashboardId,
  frame,
  now,
  savedWidgets,
  titleOf,
  onBehind,
  editing,
}: {
  config: DashboardConfig;
  dashboardId: string | null;
  frame: PageFrame;
  now: WidgetAsk["now"];
  /** Whether a widget is asked as it's saved. */
  savedWidgets: boolean;
  titleOf: (widget: Widget) => string;
  onBehind: (behind: Behind) => void;
  editing?: GridEditing;
}) {
  const root = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState<{ id: string; drop: Drop | null } | null>(null);
  const [sizing, setSizing] = useState<{ id: string; w: number; h: number } | null>(null);
  const [said, setSaid] = useState("");
  const stop = useRef<(() => void) | null>(null);
  useEffect(() => () => stop.current?.(), []);

  const sectionName = (i: number) => config.sections[i]?.title.trim() || `Section ${i + 1}`;
  const sayPlace = useCallback((next: DashboardConfig, id: string, name: string) => {
    const at = placeOf(next, id);
    if (!at) return;
    const section = next.sections[at.section];
    setSaid(`${name}: place ${at.index + 1} of ${section.widgets.length}${next.sections.length > 1 ? `, ${section.title.trim() || `section ${at.section + 1}`}` : ""}`);
  }, []);

  /** Follows the pointer until it's let go; Escape gives up. `end` gets false then. */
  const follow = (event: PointerEvent<HTMLElement>, move: (e: globalThis.PointerEvent) => void, end: (done: boolean) => void) => {
    const target = event.currentTarget;
    const pointer = event.pointerId;
    target.setPointerCapture?.(pointer);
    const onMove = (e: globalThis.PointerEvent) => e.pointerId === pointer && move(e);
    const finish = (done: boolean) => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
      window.removeEventListener("keydown", onKey, true);
      if (target.hasPointerCapture?.(pointer)) target.releasePointerCapture(pointer);
      stop.current = null;
      end(done);
    };
    const onUp = (e: globalThis.PointerEvent) => e.pointerId === pointer && finish(true);
    const onCancel = (e: globalThis.PointerEvent) => e.pointerId === pointer && finish(false);
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      finish(false);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
    window.addEventListener("keydown", onKey, true);
    stop.current = () => finish(false);
  };

  const places = (): { sections: DropSection[]; across: boolean } => {
    const sections = [...(root.current?.querySelectorAll<HTMLElement>("[data-section]") ?? [])].map((s) => {
      const { left, top, right, bottom } = s.getBoundingClientRect();
      return {
        left,
        top,
        right,
        bottom,
        widgets: [...s.querySelectorAll<HTMLElement>("[data-widget]")].map((w) => {
          const r = w.getBoundingClientRect();
          return { id: w.dataset.widget!, left: r.left, top: r.top, right: r.right, bottom: r.bottom };
        }),
      };
    });
    const grid = root.current?.querySelector<HTMLElement>("[data-cells]");
    return { sections, across: grid ? getComputedStyle(grid).gridTemplateColumns.split(" ").length > 1 : false };
  };

  const drag = (widget: Widget, event: PointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0 || !editing) return;
    event.preventDefault();
    event.currentTarget.focus();
    const area = scroller(root.current);
    let at = { x: event.clientX, y: event.clientY };
    let moved = false;
    let drop: Drop | null = null;
    let frameId = 0;
    const look = () => {
      const { sections, across } = places();
      drop = dropAt(sections, widget.id, at.x, at.y, across);
      setDragging({ id: widget.id, drop });
    };
    const roll = () => {
      const box = area === document.documentElement ? { top: 0, bottom: window.innerHeight } : area.getBoundingClientRect();
      const by = scrollBy(at.y, box.top, box.bottom);
      if (by) {
        area.scrollTop += by;
        look();
      }
      frameId = requestAnimationFrame(roll);
    };
    follow(
      event,
      (e) => {
        if (!moved && Math.hypot(e.clientX - at.x, e.clientY - at.y) < 4) return;
        if (!moved) frameId = requestAnimationFrame(roll);
        moved = true;
        at = { x: e.clientX, y: e.clientY };
        look();
      },
      (done) => {
        cancelAnimationFrame(frameId);
        setDragging(null);
        if (!done || !moved || !drop) return;
        const { place } = drop;
        editing.change((c) => moveWidget(c, widget.id, place));
        sayPlace(moveWidget(config, widget.id, place), widget.id, titleOf(widget));
      },
    );
  };

  const pull = (widget: Widget, event: PointerEvent<HTMLButtonElement>) => {
    const cell = event.currentTarget.closest<HTMLElement>("[data-widget]");
    const grid = cell?.parentElement;
    if (event.button !== 0 || !editing || !cell || !grid) return;
    event.preventDefault();
    const from = sizeOf(widget);
    const start = { x: event.clientX, y: event.clientY };
    const style = getComputedStyle(grid);
    const columns = style.gridTemplateColumns.split(" ").length;
    const gap = Number.parseFloat(style.columnGap) || 0;
    const step = { column: (grid.clientWidth + gap) / columns, row: Math.max(120, cell.offsetHeight / from.h) };
    // On two columns a width of three or four looks like two: pull from what is seen.
    const seen = { w: Math.min(from.w, columns), h: from.h };
    let size = from;
    follow(
      event,
      (e) => {
        const next = pulledSize(seen, e.clientX - start.x, e.clientY - start.y, step, columns);
        size = { w: next.w === seen.w ? from.w : next.w, h: next.h };
        setSizing({ id: widget.id, ...size });
      },
      (done) => {
        setSizing(null);
        if (!done || (size.w === from.w && size.h === from.h)) return;
        editing.change((c) => resizeWidget(c, widget.id, () => size));
        setSaid(`${titleOf(widget)}: ${sizeText(size)}`);
      },
    );
  };

  const step = (widget: Widget, by: -1 | 1) => {
    editing?.change((c) => stepWidget(c, widget.id, by));
    sayPlace(stepWidget(config, widget.id, by), widget.id, titleOf(widget));
  };
  const onGripKey = (widget: Widget, event: KeyboardEvent<HTMLButtonElement>) => {
    const by = event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : 0;
    if (by === 0) return;
    event.preventDefault();
    step(widget, by);
    focusGrip(root.current, widget.id);
  };
  const remove = (widget: Widget) => {
    const all = config.sections.flatMap((s) => s.widgets);
    const at = all.findIndex((w) => w.id === widget.id);
    const next = all[at + 1] ?? all[at - 1];
    editing?.change((c) => removeWidget(c, widget.id));
    editing?.onRemoved(widget, titleOf(widget));
    if (next) focusGrip(root.current, next.id);
    else requestAnimationFrame(() => root.current?.querySelector<HTMLElement>("[data-add]")?.focus());
  };

  const total = config.sections.length;
  return (
    <div ref={root} className="@container grid min-w-0 gap-8" data-testid="dashboard-grid">
      {editing && (
        <>
          <p id="dashboard-move-hint" className="sr-only">
            Drag it, or move it with the arrow keys.
          </p>
          <p className="sr-only" role="status" aria-live="polite">
            {said}
          </p>
        </>
      )}
      {config.sections.map((section, s) => {
        const title = section.title.trim();
        if (!editing && section.widgets.length === 0) return null;
        const onTwo = widthsOnTwo(section.widgets.map((w) => (sizing?.id === w.id ? { size: sizing } : w)));
        const onlyEmpty = editing && section.widgets.length === 0;
        return (
          <section key={s} aria-label={title || (total > 1 ? sectionName(s) : "Widgets")} className="grid min-w-0 gap-3" data-section={s}>
            {editing ? (
              (total > 1 || title) && <SectionHead title={section.title} at={s} total={total} change={editing.change} root={root} />
            ) : (
              title && (
                <h3 className="text-base font-semibold tracking-tight break-words" dir="auto">
                  {title}
                </h3>
              )
            )}
            <div className={GRID} data-cells>
              {section.widgets.map((given, i) => {
                const widget = sizing?.id === given.id ? { ...given, size: { w: sizing.w, h: sizing.h } } : given;
                const mark = dragging?.drop?.mark?.id === widget.id ? dragging.drop.mark.side : null;
                return (
                  <article
                    key={widget.id}
                    className={cn(
                      CELL,
                      dragging?.id === widget.id && "opacity-50",
                      sizing?.id === widget.id && "ring-2 ring-ring",
                      mark && "before:pointer-events-none before:absolute before:z-20 before:rounded-full before:bg-foreground @max-lg:before:inset-x-0 @max-lg:before:h-1 @lg:before:inset-y-0 @lg:before:w-1",
                      mark === "before" && "@max-lg:before:-top-2.5 @lg:before:-left-2.5",
                      mark === "after" && "@max-lg:before:-bottom-2.5 @lg:before:-right-2.5",
                    )}
                    style={cellSpan(widget, onTwo[i])}
                    aria-label={titleOf(widget)}
                    data-widget={widget.id}
                    data-testid={`widget-${widget.id}`}
                  >
                    <WidgetCard
                      ask={{ dashboardId, widget, frame, saved: savedWidgets, now }}
                      title={titleOf(widget)}
                      level={title || editing ? 4 : 3}
                      onBehind={onBehind}
                      editing={
                        editing && {
                          sections: config.sections.map((_, n) => sectionName(n)),
                          section: s,
                          first: s === 0 && i === 0,
                          last: s === total - 1 && i === section.widgets.length - 1,
                          columns: 4,
                          problem: editing.problems.get(widget.id),
                          onGrip: (e) => drag(given, e),
                          onGripKey: (e) => onGripKey(given, e),
                          onCorner: (e) => pull(given, e),
                          onEdit: () => editing.onEdit(given),
                          onCopy: () => editing.change((c) => copyWidget(c, given.id)),
                          onRemove: () => remove(given),
                          onStep: (by) => step(given, by),
                          onSection: (to) => {
                            const place = { section: to, index: config.sections[to].widgets.length };
                            editing.change((c) => moveWidget(c, given.id, place));
                            sayPlace(moveWidget(config, given.id, place), given.id, titleOf(given));
                          },
                          onSize: (size) => {
                            editing.change((c) => resizeWidget(c, given.id, () => size));
                            setSaid(`${titleOf(given)}: ${sizeText(size)}`);
                          },
                        }
                      }
                    />
                  </article>
                );
              })}
              {editing && (
                <Button
                  variant="outline"
                  className={cn("h-auto min-h-20 flex-col gap-1 rounded-2xl border-dashed whitespace-normal @lg:[grid-column:1/-1]", dragging?.drop && dragging.drop.mark === null && dragging.drop.place.section === s && "border-foreground bg-muted")}
                  onClick={() => editing.onAdd(s)}
                  aria-label={total > 1 ? `${onlyEmpty ? "Nothing here yet. " : ""}Add a widget to “${sectionName(s)}”` : undefined}
                  data-add={s}
                  data-testid="dashboard-add"
                >
                  <Plus aria-hidden />
                  {onlyEmpty ? "Nothing here yet. Add a widget" : "Add a widget"}
                </Button>
              )}
            </div>
          </section>
        );
      })}
    </div>
  );
}

function SectionHead({ title, at, total, change, root }: { title: string; at: number; total: number; change: GridEditing["change"]; root: React.RefObject<HTMLDivElement | null> }) {
  const name = title.trim() || `Section ${at + 1}`;
  const refocus = (section: number) => requestAnimationFrame(() => root.current?.querySelector<HTMLElement>(`[data-section="${section}"] input`)?.focus());
  const move = (by: -1 | 1) => {
    change((c) => moveSection(c, at, by));
    refocus(at + by);
  };
  return (
    <div className="flex min-w-0 items-center gap-1">
      <Input
        key={title}
        defaultValue={title}
        maxLength={NAME_MAX}
        placeholder={`Section ${at + 1}`}
        aria-label={`Name of section ${at + 1}`}
        className="max-w-sm min-w-0 font-medium"
        dir="auto"
        onBlur={(e) => change((c) => renameSection(c, at, e.target.value.trim()))}
        onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
      />
      <Button variant="ghost" size="icon-sm" disabled={at === 0} aria-label={`Move “${name}” up`} onClick={() => move(-1)}>
        <ArrowUp aria-hidden />
      </Button>
      <Button variant="ghost" size="icon-sm" disabled={at === total - 1} aria-label={`Move “${name}” down`} onClick={() => move(1)}>
        <ArrowDown aria-hidden />
      </Button>
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={`Remove “${name}”, keep its widgets`}
        title="Its widgets go to the section beside it"
        onClick={() => {
          change((c) => removeSection(c, at));
          refocus(Math.max(0, at - 1));
        }}
      >
        <Trash2 aria-hidden />
      </Button>
    </div>
  );
}
