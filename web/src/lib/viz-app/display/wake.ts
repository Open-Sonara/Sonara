/**
 * Sonara Visualizer (Phase 44): keeping a display's screen on, only when the person switched it on and only while music
 * plays there. Browsers give a wake lock only to pages opened over https or on the computer itself, and take it back when
 * the page is hidden: it's asked for again when the page comes back.
 * Not desktop-synced; no `next/*` imports.
 */

export type WakeSupport = { ok: true } | { ok: false; reason: string };

interface WakeSentinel {
  released: boolean;
  release(): Promise<void>;
  addEventListener(type: "release", listener: () => void): void;
}

interface WakeNavigator {
  wakeLock?: { request(type: "screen"): Promise<WakeSentinel> };
}

/** Whether this page can keep the screen on, and if not, why (VW24). */
export function wakeSupport(win: Pick<Window, "isSecureContext"> & { navigator: WakeNavigator } = window as never): WakeSupport {
  if (!win.isSecureContext)
    return { ok: false, reason: "Browsers keep a screen on only for pages opened over https or on the computer itself (localhost). This server is opened over plain http." };
  if (!win.navigator.wakeLock) return { ok: false, reason: "This browser can’t keep the screen on. Set the screen’s own power settings instead." };
  return { ok: true };
}

export interface WakeKeeper {
  /** On: keep the screen on (while the page is shown). */
  want(on: boolean): void;
  held(): boolean;
  dispose(): void;
}

export function createWakeKeeper(
  nav: WakeNavigator = navigator as never,
  doc: Pick<Document, "visibilityState" | "addEventListener" | "removeEventListener"> = document,
  onChange: (held: boolean) => void = () => undefined,
): WakeKeeper {
  let wanted = false;
  let sentinel: WakeSentinel | null = null;
  let asking = false;
  let disposed = false;

  const tell = () => onChange(sentinel !== null && !sentinel.released);

  async function take(): Promise<void> {
    if (!wanted || disposed || asking || (sentinel && !sentinel.released) || doc.visibilityState !== "visible" || !nav.wakeLock) return;
    asking = true;
    try {
      const got = await nav.wakeLock.request("screen");
      asking = false;
      if (!wanted || disposed) {
        void got.release().catch(() => undefined);
        return;
      }
      sentinel = got;
      got.addEventListener("release", () => {
        if (sentinel === got) sentinel = null;
        tell();
      });
      tell();
    } catch {
      // Refused (battery saver, a policy): the screen follows its own settings.
      asking = false;
      tell();
    }
  }

  function free(): void {
    const held = sentinel;
    sentinel = null;
    if (held && !held.released) void held.release().catch(() => undefined);
    tell();
  }

  const visible = () => {
    if (doc.visibilityState === "visible") void take();
  };
  doc.addEventListener("visibilitychange", visible);

  return {
    want(on) {
      wanted = on;
      if (on) void take();
      else free();
    },
    held: () => sentinel !== null && !sentinel.released,
    dispose() {
      disposed = true;
      wanted = false;
      doc.removeEventListener("visibilitychange", visible);
      free();
    },
  };
}
