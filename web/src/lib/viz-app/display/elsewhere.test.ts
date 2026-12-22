import { describe, expect, it, vi } from "vitest";
import { canPlace, displayAddress, openElsewhere, type ElsewhereWindow } from "./elsewhere";

const main = { availLeft: 0, availTop: 0, availWidth: 1920, availHeight: 1040, isPrimary: true };
const tv = { availLeft: 1920, availTop: 0, availWidth: 3840, availHeight: 2160, isPrimary: false };

function win(over: Partial<ElsewhereWindow> = {}): ElsewhereWindow & { open: ReturnType<typeof vi.fn> } {
  return { isSecureContext: true, screen: { isExtended: true }, getScreenDetails: async () => ({ screens: [main, tv], currentScreen: main }), open: vi.fn(() => ({ opener: {} })), ...over } as never;
}

describe("open on another screen", () => {
  it("follows this player", () => {
    expect(displayAddress("0b9c0000-0000-4000-8000-000000000002")).toBe("/visualizer-display?follow=0b9c0000-0000-4000-8000-000000000002");
    expect(displayAddress(null)).toBe("/visualizer-display");
  });

  it("places the window on the other screen where the browser can say where it is", async () => {
    const w = win();
    expect(canPlace(w)).toBe(true);
    await expect(openElsewhere(w, "/visualizer-display")).resolves.toBe("placed");
    expect(w.open).toHaveBeenCalledWith("/visualizer-display", "_blank", "popup,left=1920,top=0,width=3840,height=2160");
  });

  it("opens a plain window elsewhere: over http, with one screen, or when it isn't allowed", async () => {
    for (const w of [win({ isSecureContext: false }), win({ screen: { isExtended: false } }), win({ getScreenDetails: async () => Promise.reject(new Error("denied")) }), win({ getScreenDetails: undefined })]) {
      await expect(openElsewhere(w, "/visualizer-display")).resolves.toBe("window");
      expect(w.open).toHaveBeenLastCalledWith("/visualizer-display", "_blank");
    }
    await expect(openElsewhere(win({ isSecureContext: false, open: vi.fn(() => null) }), "/x")).resolves.toBe("blocked");
  });
});
