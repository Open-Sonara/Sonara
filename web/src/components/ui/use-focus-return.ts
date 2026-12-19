"use client";

/**
 * Where the focus goes when a dialog closes. Radix gives it back only to a dialog's own trigger: one that opens from an
 * ordinary button or from a menu would leave it at the start of the page.
 */
import { useCallback, useRef, useState } from "react";

/**
 * What somebody used to open a dialog. The item of a menu (or of a menu in a menu) or of a select's list is gone by then,
 * the button of the menu or the select isn't.
 */
export function openerOf(element: Element | null): HTMLElement | null {
  const list = element?.closest("[role=listbox]")?.id;
  let at = (list ? document.querySelector(`[aria-controls="${CSS.escape(list)}"]`) : null) ?? element;
  for (let round = 0; round < 5; round += 1) {
    const label = at?.closest("[role=menu]")?.getAttribute("aria-labelledby");
    const button = label ? document.getElementById(label) : null;
    if (!button || button === at) break;
    at = button;
  }
  // A mark in a chart (SVG) can take the focus too.
  return (at instanceof HTMLElement || at instanceof SVGElement) && at !== document.body ? (at as HTMLElement) : null;
}

/** Gives the focus to the first of `places` that is still in the page; without one, Radix does what it does. */
function focusFirst(event: Event, ...places: (HTMLElement | null | undefined)[]): void {
  const place = places.find((element) => element?.isConnected);
  if (!place) return;
  event.preventDefault();
  place.focus();
}

/**
 * For any dialog: spread it on `DialogContent`, `SheetContent` or `ConfirmDialog`. `instead`: where the focus goes when the
 * opener is gone or off by then, such as "Save" once there is nothing to save. A field that takes the focus by `autoFocus`
 * hides the opener from it: the dialog's first field gets the focus anyway, or use `useOpener`.
 */
export function useFocusReturn(instead?: () => HTMLElement | null | undefined) {
  const opener = useRef<HTMLElement | null>(null);
  return {
    onOpenAutoFocus: () => {
      opener.current = openerOf(document.activeElement);
    },
    onCloseAutoFocus: (event: Event) => {
      const off = opener.current?.matches(":disabled");
      focusFirst(event, off ? null : opener.current, instead?.(), opener.current);
    },
  };
}

/**
 * For a component that is there only while its dialog is open: what had the focus when it appeared, before a field with
 * `autoFocus` took it.
 *
 *     const back = useOpener();
 *     <SheetContent onCloseAutoFocus={back}>
 */
export function useOpener(): (event: Event) => void {
  const [opener] = useState(() => (typeof document === "undefined" ? null : openerOf(document.activeElement)));
  return useCallback((event: Event) => focusFirst(event, opener), [opener]);
}
