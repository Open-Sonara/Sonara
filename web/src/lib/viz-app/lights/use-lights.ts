"use client";

/**
 * Sonara Visualizer (Phase 44): what the pages of lights ask for, and switching them. Not desktop-synced; no `next/*` imports.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import type { UUID } from "@/lib/api/types";
import { retryViz } from "../api";
import { vizKeys } from "../keys";
import { lightsApi, lightsKeys } from "./api";
import type { LightSettings, LightsAnswer } from "./types";
import { lightsError } from "./words";

/** The lights open to you, your choices and what's on. Refreshed by the realtime event about lights. */
export function useLights(enabled = true) {
  return useQuery({ queryKey: lightsKeys.mine, queryFn: lightsApi.lights, staleTime: 15_000, retry: retryViz, enabled });
}

/** Lights on (following `deviceId`, or whatever plays) or off. */
export function useLightsSwitch() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ on, deviceId = null, lights = null }: { on: boolean; deviceId?: UUID | null; lights?: UUID[] | null }) =>
      on ? lightsApi.start({ device_id: deviceId, lights }).then(() => undefined) : lightsApi.stop().then(() => undefined),
    onError: (error) => toast.error(lightsError(error)),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: vizKeys.lights }),
  });
}

/** Change some of your choices; lights that are on follow at once. Shown before the server answers. */
export function useSaveLightSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (changes: Partial<LightSettings>) => lightsApi.saveSettings(changes),
    onMutate: async (changes) => {
      await queryClient.cancelQueries({ queryKey: lightsKeys.mine });
      const before = queryClient.getQueryData<LightsAnswer>(lightsKeys.mine);
      if (before) queryClient.setQueryData<LightsAnswer>(lightsKeys.mine, { ...before, settings: { ...before.settings, ...changes } });
      return { before };
    },
    onSuccess: ({ settings }) => {
      const now = queryClient.getQueryData<LightsAnswer>(lightsKeys.mine);
      if (now) queryClient.setQueryData<LightsAnswer>(lightsKeys.mine, { ...now, settings });
    },
    onError: (error, _changes, context) => {
      if (context?.before) queryClient.setQueryData(lightsKeys.mine, context.before);
      toast.error(lightsError(error, "Couldn’t save that."));
    },
  });
}
