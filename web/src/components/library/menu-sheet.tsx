"use client";

import { ChevronRight } from "lucide-react";
import { createContext, useContext, useId, useRef, useState, type PointerEvent, type ReactNode } from "react";
import { Slot } from "radix-ui";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { cn } from "@/lib/utils";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import type { MenuKit } from "./menu-kit";

/** Phones get bottom sheets instead of dropdowns and context menus. */
export const PHONE_QUERY = "(max-width: 767px)";

export function usePhone(): boolean {
  return useMediaQuery(PHONE_QUERY);
}

const CloseContext = createContext<() => void>(() => undefined);
const SubContext = createContext<{ open: boolean; toggle: () => void; id: string }>({ open: false, toggle: () => undefined, id: "" });

const row =
  "flex min-h-11 w-full items-center gap-3 rounded-lg px-3 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:text-muted-foreground";

function Item({ children, onSelect, disabled, variant, asChild, className }: { children: ReactNode; onSelect?: (event: Event) => void; disabled?: boolean; variant?: "default" | "destructive"; asChild?: boolean; className?: string }) {
  const close = useContext(CloseContext);
  const cls = cn(row, variant === "destructive" && "text-destructive [&_svg]:text-destructive", className);
  if (asChild) {
    return (
      <li>
        <Slot.Root className={cls} onClick={close}>
          {children}
        </Slot.Root>
      </li>
    );
  }
  return (
    <li>
      <button
        type="button"
        disabled={disabled}
        className={cls}
        onClick={() => {
          close();
          onSelect?.(new Event("select"));
        }}
      >
        {children}
      </button>
    </li>
  );
}

function Separator() {
  return <li role="separator" aria-hidden className="mx-2 my-1 h-px bg-border" />;
}

function Label({ children, className }: { children: ReactNode; className?: string }) {
  return <li className={cn("px-3 py-2 text-xs font-medium text-muted-foreground", className)}>{children}</li>;
}

/** A submenu becomes a group that opens in place. */
function Sub({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <SubContext.Provider value={{ open, toggle: () => setOpen((o) => !o), id }}>
      <li className="grid">
        <ul className="grid">{children}</ul>
      </li>
    </SubContext.Provider>
  );
}

function SubTrigger({ children, disabled }: { children: ReactNode; disabled?: boolean }) {
  const { open, toggle, id } = useContext(SubContext);
  return (
    <li>
      <button type="button" disabled={disabled} aria-expanded={open} aria-controls={id} className={row} onClick={toggle}>
        {children}
        <ChevronRight className={cn("ml-auto transition-transform motion-reduce:transition-none", open && "rotate-90")} aria-hidden />
      </button>
    </li>
  );
}

/** The open group (a dropdown's sizing classes don't apply: the sheet scrolls). */
function SubContent({ children }: { children: ReactNode; className?: string }) {
  const { open, id } = useContext(SubContext);
  if (!open) return null;
  return (
    <li>
      <ul id={id} className="ml-5 grid border-l pl-1">
        {children}
      </ul>
    </li>
  );
}

/** The menu parts as rows of a bottom sheet, so track and collection menus work the same on phones. */
export const sheetKit: MenuKit = { Item, Separator, Label, Sub, SubTrigger, SubContent };

/** A bottom sheet holding menu rows built with {@link sheetKit}. */
export function MenuSheet({ open, onOpenChange, title, description, children, testId = "menu-sheet" }: { open: boolean; onOpenChange: (open: boolean) => void; title: string; description?: string; children: ReactNode; testId?: string }) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="bottom" className="max-h-[85dvh] gap-1 overflow-y-auto rounded-t-2xl p-3 pb-safe" data-testid={testId}>
        <SheetHeader className="p-2">
          <SheetTitle className="truncate">{title}</SheetTitle>
          {description ? <SheetDescription className="truncate">{description}</SheetDescription> : <SheetDescription className="sr-only">Actions</SheetDescription>}
        </SheetHeader>
        <CloseContext.Provider value={() => onOpenChange(false)}>
          <ul className="grid">{children}</ul>
        </CloseContext.Provider>
      </SheetContent>
    </Sheet>
  );
}

/** How long a touch and hold lasts: a press this long isn't a tap. */
export const LONG_PRESS_MS = 500;

/**
 * The finger that held still to open a menu lifts over that menu, and the browser may send a click for that (Chrome's
 * touch emulation does), which would run the row under the finger: it isn't a choice, so it's dropped. The next press
 * (or key) ends the watch, so a click that never comes can't eat a real one.
 */
function dropTheReleaseClick(): void {
  if (typeof document === "undefined") return;
  const drop = (event: Event) => {
    event.preventDefault();
    event.stopPropagation();
    stop();
  };
  const stop = () => {
    document.removeEventListener("click", drop, true);
    document.removeEventListener("pointerdown", stop, true);
    document.removeEventListener("keydown", stop, true);
  };
  document.addEventListener("click", drop, true);
  document.addEventListener("pointerdown", stop, true);
  document.addEventListener("keydown", stop, true);
}

/** Touch and hold (about half a second, without moving) opens a phone's menu; right-click does too. */
export function useLongPress(onLongPress: () => void, enabled: boolean) {
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const start = useRef<{ x: number; y: number } | null>(null);
  const cancel = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    start.current = null;
  };
  if (!enabled) return {};
  return {
    onPointerDown: (e: PointerEvent) => {
      if (e.pointerType !== "touch") return;
      start.current = { x: e.clientX, y: e.clientY };
      timer.current = setTimeout(() => {
        timer.current = null;
        dropTheReleaseClick();
        onLongPress();
      }, LONG_PRESS_MS);
    },
    onPointerMove: (e: PointerEvent) => {
      if (start.current && Math.hypot(e.clientX - start.current.x, e.clientY - start.current.y) > 10) cancel();
    },
    onPointerUp: cancel,
    onPointerCancel: cancel,
    onContextMenu: (e: { preventDefault: () => void }) => {
      e.preventDefault();
      cancel();
      onLongPress();
    },
  };
}
