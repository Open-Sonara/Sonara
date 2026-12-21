"use client";

/**
 * Sonara Visualizer (Phase 44): what the view and immersive share: the keys (decisions §13), lyrics on or off for this
 * picture, next and previous preset, intensity and brightness (the person’s own, saved: the same as in the settings), and the
 * preset’s own controls.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api/errors";
import { isTypingTarget } from "@/lib/player/shortcuts";
import { loadVizSession, useVizPlayer } from "@/lib/viz-app/player";
import { useSaveVizSettings, useVizSettings } from "@/lib/viz-app/use-visualizer";

export function stepPreset(step: 1 | -1): void {
  void loadVizSession()
    .then(({ vizSession }) => vizSession().next("person", step))
    .catch(() => undefined);
}

/** Lyrics over the picture: the person's setting, switched for as long as the picture is open. */
export function useVizLyrics() {
  const settings = useVizSettings();
  const override = useVizPlayer((s) => s.lyrics);
  const on = override ?? settings.data?.settings.lyrics.on ?? false;
  const toggle = useCallback(() => {
    const now = useVizPlayer.getState().lyrics ?? settings.data?.settings.lyrics.on ?? false;
    useVizPlayer.setState({ lyrics: !now });
  }, [settings.data]);
  return { on, toggle };
}

const SAVE_AFTER_MS = 500;

/** Intensity (0–1) and brightness (0.1–1): shown at once, saved a moment after the last change. */
export function useVizLook() {
  const settings = useVizSettings();
  const save = useSaveVizSettings();
  const saved = settings.data?.settings.safety;
  const [draft, setDraft] = useState<{ intensity?: number; brightness?: number }>({});
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pending = useRef<{ intensity?: number; brightness?: number }>({});
  const { mutate } = save;
  const flush = useCallback(() => {
    const changes = pending.current;
    pending.current = {};
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    if (Object.keys(changes).length)
      mutate(
        { safety: changes },
        {
          onSettled: () => setDraft({}),
          onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
        },
      );
  }, [mutate]);
  useEffect(() => () => flush(), [flush]);
  const set = useCallback(
    (changes: { intensity?: number; brightness?: number }) => {
      pending.current = { ...pending.current, ...changes };
      setDraft((d) => ({ ...d, ...changes }));
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(flush, SAVE_AFTER_MS);
    },
    [flush],
  );
  const intensity = draft.intensity ?? saved?.intensity ?? 1;
  const brightness = draft.brightness ?? saved?.brightness ?? 1;
  return { ready: Boolean(saved), intensity, brightness, set };
}

const round = (n: number) => Math.round(n * 100) / 100;

/** Keys that are the picture's own: N/P presets and L lyrics everywhere it is open; F, I and ↑/↓ in immersive. */
export function useVizKeys(where: "view" | "immersive", extra: { onFullscreen?: () => void; onInfo?: () => void } = {}) {
  const lyrics = useVizLyrics();
  const look = useVizLook();
  const latest = useRef({ lyrics, look, extra });
  useEffect(() => {
    latest.current = { lyrics, look, extra };
  });
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
      if (isTypingTarget(event.target)) return;
      const el = event.target instanceof Element ? event.target : null;
      // Menus, lists and sliders keep their own keys; so do dialogs that aren't the picture's.
      if (el?.closest("[role=menu], [role=listbox], [role=slider], [role=radiogroup]")) return;
      const dialog = el?.closest("[role=dialog], [role=alertdialog]");
      if (dialog && !dialog.closest("[data-viz-host]")) return;
      const { lyrics, look, extra } = latest.current;
      const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
      const act = (run: () => void) => {
        event.preventDefault();
        run();
      };
      if (event.repeat && key !== "ArrowUp" && key !== "ArrowDown") return;
      switch (key) {
        case "n":
          return act(() => stepPreset(1));
        case "p":
          return act(() => stepPreset(-1));
        case "l":
          return act(lyrics.toggle);
        case "f":
          if (where === "immersive" && extra.onFullscreen) act(extra.onFullscreen);
          return;
        case "i":
          if (where === "immersive" && extra.onInfo) act(extra.onInfo);
          return;
        case "ArrowUp":
        case "ArrowDown":
          if (where !== "immersive" || !look.ready) return;
          return act(() => look.set({ intensity: round(Math.min(1, Math.max(0, look.intensity + (key === "ArrowUp" ? 0.1 : -0.1)))) }));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [where]);
}

/** The preset's own controls that do something in the picture drawn now, and moving them (the session keeps them). */
export function useVizQuick() {
  const quick = useVizPlayer((s) => s.quick);
  const set = useCallback((id: string, value: number | boolean | string) => {
    void loadVizSession()
      .then(({ vizSession }) => vizSession().setControl(id, value))
      .catch(() => undefined);
  }, []);
  const reset = useCallback(() => {
    void loadVizSession()
      .then(({ vizSession }) => vizSession().resetControls())
      .catch(() => undefined);
  }, []);
  const changed = quick.some((c) => (c.type === "number" ? Math.abs(Number(c.value) - Number(c.initial)) > 0.005 : c.value !== c.initial));
  return { quick, set, reset, changed };
}
