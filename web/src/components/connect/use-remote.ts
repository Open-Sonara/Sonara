"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { tracksApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { ConnectState, Device, RepeatModeApi } from "@/lib/api/types";
import { interpolatePosition, type CommandAction } from "@/lib/connect/protocol";
import { toPlayerTrack } from "@/lib/library/track-mapping";
import type { Track } from "@/lib/player/types";
import { selectRemoteDevice, selectRemoteState, sendConnect, useConnectStore } from "@/stores/connect-store";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";

/** The other device that holds playback, when there is one; the player then works as its remote. */
export function useRemoteDevice(): Device | null {
  return useConnectStore(selectRemoteDevice);
}

export function useRemoteState(): ConnectState | null {
  return useConnectStore(selectRemoteState);
}

/** The remote device's position in seconds, moving on between its reports while it plays. */
export function useRemotePosition(): number {
  const state = useRemoteState();
  const at = useConnectStore((s) => s.stateAt);
  const playing = Boolean(state?.playing);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(timer);
  }, [playing]);
  return interpolatePosition(state, at, Math.max(now, at)) / 1000;
}

function optimistic(action: CommandAction, value: unknown, state: ConnectState | null): Partial<ConnectState> | null {
  switch (action) {
    case "play":
      return { playing: true };
    case "pause":
      return { playing: false };
    case "toggle":
      return { playing: !state?.playing };
    case "seek":
      return typeof value === "number" ? { position_ms: value } : null;
    case "volume":
      return typeof value === "number" ? { volume: value } : null;
    case "shuffle":
      return typeof value === "boolean" ? { shuffle: value } : null;
    case "repeat":
      return { repeat: value as RepeatModeApi };
    default:
      return null;
  }
}

/** Sends a command to the device that holds playback. */
export function sendRemoteCommand(action: CommandAction, value?: number | boolean | RepeatModeApi): boolean {
  const store = useConnectStore.getState();
  const remote = selectRemoteDevice(store);
  if (!remote) return false;
  const sent = sendConnect({ type: "command", target: remote.id, action, ...(value === undefined ? {} : { value }) });
  if (!sent) {
    toast.error(`Couldn’t reach ${remote.name}. Check your connection and try again.`);
    return false;
  }
  const patch = optimistic(action, value, store.state);
  if (patch) store.patchState(patch);
  return true;
}

/**
 * The track the player shows: the remote device's while it holds playback, otherwise the local one. For the remote one
 * the library's current details win; this browser's queued copy (which may be days old) only shows until they load.
 */
export function useDisplayedTrack(): { track: Track | null; remote: Device | null } {
  const remote = useRemoteDevice();
  const remoteTrackId = useConnectStore((s) => selectRemoteState(s)?.track_id ?? null);
  const local = usePlayerStore((s) => selectCurrentEntry(s)?.track ?? null);
  const queued = usePlayerStore((s) => (remoteTrackId ? (s.queue.find((e) => e.track.id === remoteTrackId)?.track ?? null) : null));
  const fetched = useQuery({
    queryKey: queryKeys.track(remoteTrackId ?? ""),
    queryFn: () => tracksApi.get(remoteTrackId!),
    enabled: Boolean(remote && remoteTrackId),
    staleTime: 60_000,
    select: toPlayerTrack,
  });
  if (!remote) return { track: local, remote: null };
  return { track: remoteTrackId ? (fetched.data ?? queued ?? null) : null, remote };
}

let volumeBeforeMute = 0.8;

/** Mute or unmute the remote device (by volume, which is all a remote can set). */
export function toggleRemoteMute(): void {
  const volume = selectRemoteState(useConnectStore.getState())?.volume ?? 1;
  if (volume > 0) {
    volumeBeforeMute = volume;
    sendRemoteCommand("volume", 0);
  } else {
    sendRemoteCommand("volume", volumeBeforeMute || 0.8);
  }
}
