"use client";

import { useCallback, useEffect, useRef } from "react";
import { toast } from "sonner";
import { meApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/auth-provider";
import type { PlaybackPrefs } from "@/lib/player/sound";
import { usePlaybackSettings } from "@/stores/playback-settings-store";

let saveTimer: number | null = null;

/**
 * The listener's sound settings. Changes apply to playback at once and are
 * saved to preferences.playback shortly after (other preference keys kept).
 */
export function usePlaybackPrefs() {
  const prefs = usePlaybackSettings((s) => s.prefs);
  const { preferences, applyPreferences } = useAuth();
  const latest = useRef(preferences);
  useEffect(() => {
    latest.current = preferences;
  }, [preferences]);

  const update = useCallback(
    (patch: Partial<PlaybackPrefs>) => {
      const store = usePlaybackSettings.getState();
      store.patch(patch);
      store.setDirty(true);
      if (saveTimer !== null) window.clearTimeout(saveTimer);
      saveTimer = window.setTimeout(async () => {
        saveTimer = null;
        const base = latest.current;
        if (!base) return;
        try {
          // theme_id isn't sent: the server keeps it (a theme switched off since must not block this save).
          const body = { ...base, preferences: { ...base.preferences, playback: usePlaybackSettings.getState().prefs } };
          delete body.theme_id;
          const saved = await meApi.updatePreferences(body);
          if (saveTimer === null) usePlaybackSettings.getState().setDirty(false);
          applyPreferences(saved);
        } catch (error) {
          usePlaybackSettings.getState().setDirty(false);
          toast.error(errorMessage(error, "Couldn’t save your playback settings."));
        }
      }, 600);
    },
    [applyPreferences],
  );
  return { prefs, update, ready: Boolean(preferences) };
}
