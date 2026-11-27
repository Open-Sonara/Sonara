/**
 * localStorage access that never throws: private windows, blocked site data
 * and server rendering all degrade to "nothing stored".
 */
export const safeStorage = {
  getItem(key: string): string | null {
    try {
      return typeof window === "undefined" ? null : window.localStorage.getItem(key);
    } catch {
      return null;
    }
  },
  setItem(key: string, value: string): void {
    try {
      if (typeof window !== "undefined") window.localStorage.setItem(key, value);
    } catch {
      // Storage full or unavailable: persistence is a convenience only.
    }
  },
  removeItem(key: string): void {
    try {
      if (typeof window !== "undefined") window.localStorage.removeItem(key);
    } catch {
      // ignore
    }
  },
};
