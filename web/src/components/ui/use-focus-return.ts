"use client";

import { useRef } from "react";

/**
 * Gives the focus back to what opened a dialog. Radix does that for a dialog with a trigger of its own; one that a page opens
 * from its state leaves the focus at the page's start. Spread it on `DialogContent`. A field that takes the focus by
 * `autoFocus` hides the opener from it: the dialog's first field gets the focus anyway.
 */
export function useFocusReturn() {
  const opener = useRef<HTMLElement | null>(null);
  return {
    onOpenAutoFocus: () => {
      opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    },
    onCloseAutoFocus: (event: Event) => {
      if (!opener.current?.isConnected) return;
      event.preventDefault();
      opener.current.focus();
    },
  };
}
