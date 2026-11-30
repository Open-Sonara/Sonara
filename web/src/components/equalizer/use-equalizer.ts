"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect } from "react";
import { toast } from "sonner";
import { usePlaybackPrefs } from "@/components/player/use-playback-prefs";
import { eqApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { EqChain, EqPreset, TrackEq, TrackEqMode } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { graphicBands, type EqSettings } from "@/lib/player/eq";
import { SAVED_PRESET, matchEqPreset, presetChain } from "@/lib/player/sound";
import { editTrackEq, removeTrackEq, requestTrackEqs, saveTrackEq, useTrackEqStore } from "@/lib/player/track-eq";
import { usePlaybackSettings } from "@/stores/playback-settings-store";

const NO_PRESETS: EqPreset[] = [];

/** The listener's saved presets (sorted by name). */
export function useEqPresets() {
  const { user } = useAuth();
  const query = useQuery({ queryKey: queryKeys.eqPresets, queryFn: () => eqApi.presets(), enabled: Boolean(user), staleTime: 60_000 });
  return { presets: query.data?.items ?? NO_PRESETS, query };
}

/** A built-in preset's chain or one of the listener's (`saved:<id>`). */
export function chainForPreset(key: string, presets: readonly EqPreset[]): EqChain | null {
  if (key.startsWith(SAVED_PRESET)) {
    const preset = presets.find((p) => `${SAVED_PRESET}${p.id}` === key);
    return preset ? { bands: preset.bands, preamp_db: preset.preamp_db } : null;
  }
  return presetChain(key);
}

/** The default EQ (preferences.playback.eq): heard at once, saved with the other sound settings. */
export function useDefaultEq() {
  const { prefs, update, ready } = usePlaybackPrefs();
  const { presets } = useEqPresets();
  // Read the store, not the render's copy: a drag sends several changes between renders.
  const current = () => usePlaybackSettings.getState().prefs.eq;
  const setChain = useCallback(
    (chain: EqChain) => update({ eq: { ...current(), bands: chain.bands, preamp_db: chain.preamp_db }, eq_preset: matchEqPreset(chain, presets) }),
    [update, presets],
  );
  const setFlags = useCallback((flags: Partial<Pick<EqSettings, "enabled" | "auto_gain">>) => update({ eq: { ...current(), ...flags } }), [update]);
  const applyPreset = useCallback(
    (key: string) => {
      const chain = chainForPreset(key, presets);
      if (chain) update({ eq: { ...current(), bands: chain.bands, preamp_db: chain.preamp_db }, eq_preset: key });
    },
    [update, presets],
  );
  return { eq: prefs.eq, preset: prefs.eq_preset, ready, presets, setChain, setFlags, applyPreset };
}

/** A song's own EQ: undefined while it's being looked up, null when the song uses the default. */
export function useSongEq(trackId: string) {
  const eq = useTrackEqStore((s) => s.byTrack[trackId]);
  const failed = useTrackEqStore((s) => Boolean(s.failed[trackId]));
  useEffect(() => {
    // The editor shows what is stored now (another device may have changed it).
    requestTrackEqs([trackId], { force: true });
  }, [trackId]);
  const queryClient = useQueryClient();
  const onError = useCallback((error: unknown) => toast.error(errorMessage(error, "Couldn’t save this song’s EQ.")), []);
  const change = useCallback(
    (next: EqChain & { mode: TrackEqMode }) => editTrackEq(trackId, { mode: next.mode, bands: next.bands, preamp_db: next.preamp_db }, onError),
    [trackId, onError],
  );
  /** Gives the song its own EQ: on top of the default starts flat; instead of it starts from the default. */
  const create = useCallback(
    async (mode: TrackEqMode) => {
      const base = usePlaybackSettings.getState().prefs.eq;
      const chain: EqChain = mode === "replace" ? { bands: base.bands, preamp_db: base.preamp_db } : { bands: graphicBands([]), preamp_db: 0 };
      try {
        await saveTrackEq(trackId, { mode, ...chain });
        void queryClient.invalidateQueries({ queryKey: queryKeys.trackEqList });
      } catch (error) {
        onError(error);
      }
    },
    [trackId, onError, queryClient],
  );
  const remove = useCallback(async () => {
    try {
      await removeTrackEq(trackId);
      void queryClient.invalidateQueries({ queryKey: queryKeys.trackEqList });
      toast.success("This song uses the default EQ again.");
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t remove this song’s EQ."));
    }
  }, [trackId, queryClient]);
  const retry = useCallback(() => requestTrackEqs([trackId], { force: true }), [trackId]);
  return { eq: eq as TrackEq | null | undefined, failed: failed && eq === undefined, retry, change, create, remove };
}
