"use client";

/**
 * Sonara Visualizer (Phase 44): what the player's picture needs from the page: whether it's there for this person, and how
 * it runs on this device (`GET/PUT /visualizer/settings/devices/{id}`, kept in this browser for the next start and for
 * when there is no device id). Nothing of the engine.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";
import { useAuth } from "@/lib/auth/auth-provider";
import { retryViz, vizApi } from "@/lib/viz-app/api";
import { cachedDevice, keepDevice } from "@/lib/viz-app/device";
import { vizKeys } from "@/lib/viz-app/keys";
import { canUseVisualizer, vizBuilt } from "@/lib/viz-app/nav";
import type { VizDeviceSettings, VizDeviceSettingsAnswer } from "@/lib/viz-app/types";
import { useConnectStore } from "@/stores/connect-store";

/** The player's Visualizer is built, the person may stream, and it's on for the server and for them. */
export function useVizAvailable(): boolean {
  const { user, features } = useAuth();
  return vizBuilt("player") && canUseVisualizer(user) && features?.visualizer === true;
}

/** The key of this browser's own copy, while there is no device id. */
const HERE = "this-browser";

/**
 * This device's settings: the server's once known, this browser's copy until then. `saved`: false while they live only in
 * this browser (no device id: Sonara Connect is off here).
 */
export function useVizDevice(enabled = true) {
  const deviceId = useConnectStore((s) => s.deviceId);
  const queryClient = useQueryClient();
  const cached = useMemo(() => cachedDevice(), []);
  const key = vizKeys.device(deviceId ?? HERE);
  const query = useQuery({
    queryKey: key,
    queryFn: (): Promise<VizDeviceSettingsAnswer> => (deviceId ? vizApi.deviceSettings(deviceId) : Promise.resolve({ device_id: HERE, settings: cachedDevice(), updated_at: null })),
    enabled,
    staleTime: 60_000,
    retry: retryViz,
  });
  const save = useMutation({
    mutationFn: async (settings: VizDeviceSettings): Promise<VizDeviceSettingsAnswer> => {
      keepDevice(settings);
      return deviceId ? vizApi.saveDeviceSettings(deviceId, settings) : { device_id: HERE, settings, updated_at: null };
    },
    onMutate: (settings) => {
      const before = queryClient.getQueryData<VizDeviceSettingsAnswer>(key);
      queryClient.setQueryData<VizDeviceSettingsAnswer>(key, { device_id: deviceId ?? HERE, updated_at: null, ...before, settings });
      return { before };
    },
    onSuccess: (answer) => queryClient.setQueryData(key, answer),
    onError: (_error, _settings, context) => {
      if (context?.before) queryClient.setQueryData(key, context.before);
      void queryClient.invalidateQueries({ queryKey: key });
    },
  });
  const settings = query.data?.settings ?? cached;
  return { deviceId, settings, query, save, saved: Boolean(deviceId) };
}
