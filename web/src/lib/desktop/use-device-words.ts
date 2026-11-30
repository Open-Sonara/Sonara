"use client";

import { useSyncExternalStore } from "react";
import { deviceWords, inDesktopApp } from "./bridge";

const subscribe = () => () => {};

/**
 * `deviceWords` for components: the server renders the browser wording and the desktop app switches to its own right
 * after hydration, without a mismatch.
 */
export function useDeviceWords(): ReturnType<typeof deviceWords> {
  return deviceWords(useSyncExternalStore(subscribe, inDesktopApp, () => false));
}
