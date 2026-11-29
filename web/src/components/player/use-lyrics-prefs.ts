"use client";

import { useCallback, useEffect, useRef } from "react";
import { toast } from "sonner";
import { meApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/auth-provider";
import { readLyricsPrefs, type LyricsPrefs } from "@/lib/player/lyrics-display";
import { useLyricsPrefsStore } from "@/stores/lyrics-prefs-store";

let saveTimer: number | null = null;

/** Mirrors preferences.lyrics into the store (unless a change of the listener's is still being saved). */
export function LyricsPrefsSync() {
  const { preferences } = useAuth();
  useEffect(() => {
    if (preferences && !useLyricsPrefsStore.getState().dirty) useLyricsPrefsStore.getState().setPrefs(readLyricsPrefs(preferences.preferences));
  }, [preferences]);
  return null;
}

/** The listener's lyrics display choices: applied at once, saved to preferences.lyrics shortly after. */
export function useLyricsPrefs() {
  const prefs = useLyricsPrefsStore((s) => s.prefs);
  const { preferences, applyPreferences } = useAuth();
  const latest = useRef(preferences);
  useEffect(() => {
    latest.current = preferences;
  }, [preferences]);

  const update = useCallback(
    (patch: Partial<LyricsPrefs>) => {
      const store = useLyricsPrefsStore.getState();
      store.patch(patch);
      store.setDirty(true);
      if (saveTimer !== null) window.clearTimeout(saveTimer);
      saveTimer = window.setTimeout(async () => {
        saveTimer = null;
        const base = latest.current;
        if (!base) return;
        try {
          // theme_id isn't sent: the server keeps it (a theme switched off since must not block this save).
          const body = { ...base, preferences: { ...base.preferences, lyrics: useLyricsPrefsStore.getState().prefs } };
          delete body.theme_id;
          const saved = await meApi.updatePreferences(body);
          if (saveTimer === null) useLyricsPrefsStore.getState().setDirty(false);
          applyPreferences(saved);
        } catch (error) {
          useLyricsPrefsStore.getState().setDirty(false);
          toast.error(errorMessage(error, "Couldn’t save your lyrics settings."));
        }
      }, 600);
    },
    [applyPreferences],
  );
  return { prefs, update, ready: Boolean(preferences) };
}
