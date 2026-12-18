"use client";

/**
 * Sonara Insights (Phase 43): where the focus goes back to when a dialog closes. A dialog opened from a menu loses its way
 * back, because the menu's item is gone by then: this remembers the button the menu belongs to. For components that are
 * there only while their dialog is open:
 *
 *     const back = useOpener();
 *     <SheetContent onCloseAutoFocus={back}>
 */
import { useCallback, useState } from "react";

/** The button a menu (or a menu in a menu) was opened with; anything else is its own opener. */
export function openerOf(element: Element | null): HTMLElement | null {
  let at = element;
  for (let round = 0; round < 5; round += 1) {
    const label = at?.closest("[role=menu]")?.getAttribute("aria-labelledby");
    const button = label ? document.getElementById(label) : null;
    if (!button || button === at) break;
    at = button;
  }
  return at instanceof HTMLElement || at instanceof SVGElement ? (at as HTMLElement) : null;
}

export function useOpener(): (event: Event) => void {
  const [opener] = useState(() => (typeof document === "undefined" ? null : openerOf(document.activeElement)));
  return useCallback(
    (event: Event) => {
      if (!opener?.isConnected || opener === document.body) return;
      event.preventDefault();
      opener.focus();
    },
    [opener],
  );
}
