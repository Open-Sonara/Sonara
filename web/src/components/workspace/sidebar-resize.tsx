"use client";

import { useRef, useState, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { useLayout } from "@/lib/workspace/use-workspace";
import { clamp, LEFT_WIDTH, modeForWidth } from "@/lib/workspace/workspace";

/** Dragging (or the arrow keys on the handle) resizes the left sidebar; the width is saved when the drag ends. */
export function useSidebarResize() {
  const { layout, update } = useLayout();
  const [width, setWidth] = useState<number | null>(null);
  const resizing = useRef<{ startX: number; startW: number } | null>(null);
  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    resizing.current = { startX: e.clientX, startW: layout.left.width };
  };
  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!resizing.current) return;
    setWidth(clamp(resizing.current.startW + e.clientX - resizing.current.startX, LEFT_WIDTH.min, LEFT_WIDTH.max));
  };
  const onEnd = () => {
    if (resizing.current && width !== null) update({ left: { width, mode: modeForWidth(width) } }, { delay: 0 });
    resizing.current = null;
    setWidth(null);
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const delta = e.key === "ArrowLeft" ? -16 : e.key === "ArrowRight" ? 16 : 0;
    if (!delta) return;
    e.preventDefault();
    const next = clamp(layout.left.width + delta, LEFT_WIDTH.min, LEFT_WIDTH.max);
    update({ left: { width: next, mode: modeForWidth(next) } });
  };
  return { width: width ?? layout.left.width, handlers: { onPointerDown, onPointerMove, onPointerUp: onEnd, onPointerCancel: onEnd, onKeyDown } };
}

export function SidebarResizeHandle({ label, width, handlers, testId }: { label: string; width: number; handlers: ReturnType<typeof useSidebarResize>["handlers"]; testId?: string }) {
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuemin={LEFT_WIDTH.min}
      aria-valuemax={LEFT_WIDTH.max}
      aria-valuenow={width}
      tabIndex={0}
      {...handlers}
      className="absolute inset-y-0 -right-1 z-10 w-2 cursor-col-resize outline-none hover:bg-brand/30 focus-visible:bg-brand/50"
      data-testid={testId}
    />
  );
}
