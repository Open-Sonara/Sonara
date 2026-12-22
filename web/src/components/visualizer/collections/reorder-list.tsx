"use client";

/**
 * Sonara Visualizer (Phase 44), U2: a list whose rows can be put in another order: by dragging (a line shows where it
 * goes), with Alt+↑/↓ on a row, or with "Move up"/"Move down" in the row's menu (`moves` gives the row what it needs).
 * Each move is said aloud for screen readers. Used by collections and rules.
 */
import { GripVertical } from "lucide-react";
import { type DragEvent, type KeyboardEvent, type ReactNode, useId, useState } from "react";
import { cn } from "@/lib/utils";

export interface RowMoves {
  index: number;
  first: boolean;
  last: boolean;
  /** Moves this row by some places (−1 up, 1 down) or to the top or the end. */
  move: (to: "up" | "down" | "top" | "bottom") => void;
}

export function ReorderList<T>({
  items,
  keyOf,
  nameOf,
  label,
  onMove,
  disabled = false,
  className,
  rowClassName,
  children,
  testId,
}: {
  items: readonly T[];
  keyOf: (item: T) => string;
  /** For what's said after a move. */
  nameOf: (item: T) => string;
  label: string;
  onMove: (from: number, to: number) => void;
  disabled?: boolean;
  className?: string;
  rowClassName?: string;
  children: (item: T, moves: RowMoves) => ReactNode;
  testId?: string;
}) {
  const id = useId();
  const [dragging, setDragging] = useState<number | null>(null);
  const [target, setTarget] = useState<number | null>(null);
  const [said, setSaid] = useState("");

  const moveTo = (from: number, to: number, focus = false) => {
    const place = Math.max(0, Math.min(items.length - 1, to));
    if (place === from) return;
    const key = keyOf(items[from]);
    onMove(from, place);
    setSaid(`Moved ${nameOf(items[from])} to place ${place + 1} of ${items.length}.`);
    if (focus) requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-reorder="${CSS.escape(id)}"] [data-row-key="${CSS.escape(key)}"]`)?.focus());
  };
  const movesOf = (index: number): RowMoves => ({
    index,
    first: index === 0,
    last: index === items.length - 1,
    move: (to) => moveTo(index, to === "up" ? index - 1 : to === "down" ? index + 1 : to === "top" ? 0 : items.length - 1, true),
  });

  const onKeyDown = (event: KeyboardEvent<HTMLLIElement>, index: number) => {
    if (disabled || event.target !== event.currentTarget || !event.altKey || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return;
    event.preventDefault();
    moveTo(index, index + (event.key === "ArrowUp" ? -1 : 1), true);
  };
  const onDragOver = (event: DragEvent<HTMLLIElement>, index: number) => {
    if (dragging === null) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    const rect = event.currentTarget.getBoundingClientRect();
    const next = event.clientY < rect.top + rect.height / 2 ? index : index + 1;
    if (next !== target) setTarget(next);
  };
  const end = () => {
    setDragging(null);
    setTarget(null);
  };
  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    if (dragging !== null && target !== null) moveTo(dragging, target > dragging ? target - 1 : target);
    end();
  };

  return (
    <>
      {!disabled && items.length > 1 && (
        <p id={`${id}-help`} className="sr-only">
          Press Alt with the up or down arrow to move a row.
        </p>
      )}
      <ul data-reorder={id} aria-label={label} aria-describedby={!disabled && items.length > 1 ? `${id}-help` : undefined} className={cn("grid", className)} onDrop={onDrop} onDragOver={(e) => dragging !== null && e.preventDefault()} data-testid={testId}>
        {items.map((item, index) => (
          <li
            key={keyOf(item)}
            data-row-key={keyOf(item)}
            tabIndex={disabled ? undefined : 0}
            draggable={!disabled && items.length > 1}
            onDragStart={(e) => {
              setDragging(index);
              e.dataTransfer.effectAllowed = "move";
              e.dataTransfer.setData("text/plain", keyOf(item));
            }}
            onDragEnd={end}
            onDragOver={(e) => onDragOver(e, index)}
            onKeyDown={(e) => onKeyDown(e, index)}
            className={cn("relative flex min-w-0 items-center gap-2 rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-ring", dragging === index && "opacity-40", rowClassName)}
          >
            {target === index && dragging !== null && <span aria-hidden className="absolute -top-px right-2 left-2 h-0.5 rounded-full bg-brand" />}
            {target === items.length && index === items.length - 1 && dragging !== null && <span aria-hidden className="absolute right-2 -bottom-px left-2 h-0.5 rounded-full bg-brand" />}
            {!disabled && items.length > 1 && <GripVertical aria-hidden className="hidden size-4 shrink-0 cursor-grab text-muted-foreground sm:block" />}
            {children(item, movesOf(index))}
          </li>
        ))}
      </ul>
      <p className="sr-only" aria-live="polite">
        {said}
      </p>
    </>
  );
}
