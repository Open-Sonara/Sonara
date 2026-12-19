"use client";

/**
 * Sonara Insights (Phase 43), W5: where focus goes when a dialog closes. Radix gives it back only to a dialog's own trigger;
 * these open from ordinary buttons and from menus, so without this it would fall to the start of the page.
 */
import { useRef } from "react";
import { focusInstead } from "@/components/blend/people/parts";

/** What somebody used to open a dialog. An item of a menu is gone by then, its button isn't. */
function openerOf(element: Element | null): HTMLElement | null {
  const menu = element?.closest('[role="menu"]');
  const by = menu ? document.getElementById(menu.getAttribute("aria-labelledby") ?? "") : element;
  return by instanceof HTMLElement && by !== document.body ? by : null;
}

/** For a `DialogContent` or a `ConfirmDialog`: `{...useFocusBack()}`. `instead`: where it goes when the opener is gone or off. */
export function useFocusBack(instead?: () => HTMLElement | null | undefined) {
  const opener = useRef<HTMLElement | null>(null);
  return {
    onOpenAutoFocus: () => {
      opener.current = openerOf(document.activeElement);
    },
    onCloseAutoFocus: (event: Event) => {
      const off = opener.current?.matches(":disabled"); // such as “Save”, once there is nothing to save
      focusInstead(event, off ? instead?.() : opener.current, instead?.());
    },
  };
}
