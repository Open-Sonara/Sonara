/**
 * Sonara Visualizer (Phase 44): "Open on another screen" from the visualizer: a display of this player, on the other monitor
 * when the browser can say where it is (the Window Management API, Chromium, https or localhost, asked once), else in a new
 * window to move there. Not desktop-synced; no `next/*` imports.
 */
import { DISPLAY_PATH } from "../displays/words";

interface ScreenLike {
  availLeft: number;
  availTop: number;
  availWidth: number;
  availHeight: number;
  isPrimary?: boolean;
}

export interface ElsewhereWindow {
  isSecureContext: boolean;
  screen: { isExtended?: boolean };
  getScreenDetails?: () => Promise<{ screens: ScreenLike[]; currentScreen: ScreenLike }>;
  open(url: string, target: string, features?: string): { opener: unknown } | null;
}

/** The display's address that follows this player. */
export function displayAddress(deviceId: string | null): string {
  return deviceId ? `${DISPLAY_PATH}?follow=${encodeURIComponent(deviceId)}` : DISPLAY_PATH;
}

/** Whether the browser may place a window on another screen by itself. */
export function canPlace(win: Pick<ElsewhereWindow, "isSecureContext" | "screen" | "getScreenDetails">): boolean {
  return win.isSecureContext && typeof win.getScreenDetails === "function" && win.screen.isExtended === true;
}

export type Opened = "placed" | "window" | "blocked";

/** Opens the display: on the other screen when that can be known, else as a new window. */
export async function openElsewhere(win: ElsewhereWindow, url: string): Promise<Opened> {
  if (canPlace(win)) {
    try {
      const details = await win.getScreenDetails!();
      const other = details.screens.find((s) => s !== details.currentScreen && !(s.availLeft === details.currentScreen.availLeft && s.availTop === details.currentScreen.availTop));
      if (other) {
        const opened = win.open(url, "_blank", `popup,left=${other.availLeft},top=${other.availTop},width=${other.availWidth},height=${other.availHeight}`);
        if (opened) {
          opened.opener = null;
          return "placed";
        }
        return "blocked";
      }
    } catch {
      // Not allowed: a plain window then.
    }
  }
  const opened = win.open(url, "_blank");
  if (!opened) return "blocked";
  opened.opener = null;
  return "window";
}
