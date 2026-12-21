"use client";

import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { toast } from "sonner";
import { queryKeys } from "@/lib/api/query-keys";
import type { ConnectState, DeviceCreateRequest, ItemList, Device } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { ConnectClient } from "@/lib/connect/connect-client";
import { CLIENT_NAME, CLIENT_VERSION, describeDesktop, describeDevice } from "@/lib/connect/device-info";
import { desktopBridge, deviceWords, inDesktopApp } from "@/lib/desktop/bridge";
import { HEARTBEAT_INTERVAL_MS, ReportScheduler, interpolatePosition, stateValidAt, type ServerEvent } from "@/lib/connect/protocol";
import { devicesApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import { currentPlayId, expectPlay, handOverPlay } from "@/lib/player/play-reporting";
import { flushQueueSync, reloadServerQueue, queueSyncVersion } from "@/lib/player/queue-sync-controller";
import { AUTOPLAY_BLOCKED_EVENT, playableFormats } from "@/lib/player/sound";
import { runVizCommand } from "@/lib/viz-app/commands";
import type { PlaySourceKind, RepeatMode } from "@/lib/player/types";
import { applyLiveNotification } from "@/components/notifications/use-notifications";
import { useConnectStore } from "@/stores/connect-store";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";

function describeThisDevice(): DeviceCreateRequest {
  // In the Sonara desktop app the device is the app (named after the computer), not "Chrome on Windows".
  const desktop = desktopBridge();
  const client = desktop
    ? describeDesktop(desktop)
    : { ...describeDevice(navigator.userAgent, navigator.maxTouchPoints ?? 0), client_name: CLIENT_NAME, client_version: CLIENT_VERSION };
  let formats: string[] = [];
  try {
    const probe = document.createElement("audio");
    formats = playableFormats((mime) => probe.canPlayType(mime));
  } catch {
    // No audio element (very old browser): the server assumes the common browser formats.
  }
  return { ...client, capabilities: { formats, remote_control: true } };
}

/** What this device is playing, as a Connect state report. */
function localState(): ConnectState | null {
  const s = usePlayerStore.getState();
  const entry = selectCurrentEntry(s);
  if (!entry) return null;
  const duration = s.duration > 0 ? s.duration : entry.track.duration_ms / 1000;
  const playId = currentPlayId(entry.track.id);
  return {
    track_id: entry.track.id,
    position_ms: Math.max(0, Math.round(s.currentTime * 1000)),
    duration_ms: Math.max(0, Math.round(duration * 1000)),
    playing: s.isPlaying,
    volume: s.muted ? 0 : Math.round(s.volume * 1000) / 1000,
    shuffle: s.shuffle,
    repeat: s.repeat,
    ...(queueSyncVersion() !== undefined ? { queue_version: queueSyncVersion() } : {}),
    // Phase 43: the device that takes over goes on with this play, and knows what started the song.
    ...(playId ? { play_id: playId } : {}),
    ...(entry.source ? { source_kind: entry.source.kind, ...(entry.source.ref ? { source_ref: entry.source.ref } : {}) } : {}),
  };
}

/** Sends this device's state now (set while Connect runs). */
let reportLocalNow: (() => void) | null = null;
/** Registers this browser again (set while Connect runs). */
let reregister: (() => void) | null = null;

/**
 * Moves playback to a device. When this browser is the one playing, it reports its position and saves
 * the queue first, so the other device continues from exactly here.
 */
export async function transferPlayback(deviceId: string): Promise<void> {
  if (usePlayerStore.getState().queue.length > 0) {
    reportLocalNow?.();
    await flushQueueSync();
  }
  try {
    await devicesApi.transfer(deviceId, true);
  } catch (error) {
    // This browser's device was removed elsewhere: register it again.
    if (isApiError(error) && error.status === 404 && deviceId === useConnectStore.getState().deviceId) reregister?.();
    throw error;
  }
}

/** The server doesn't know this browser's device id (a 404 for it): register again. */
export function reregisterThisDevice(): void {
  reregister?.();
}

let followTimer: ReturnType<typeof setTimeout> | null = null;

/**
 * While another device plays, keep this browser’s copy of the queue close (the queue panel shows it, and
 * "play here" starts from it): when that device plays a track this copy doesn’t have, reload the queue.
 * (`queue_version` can’t tell: the server bumps it on every position save.)
 */
function followRemoteQueue(state: ConnectState): void {
  const me = useConnectStore.getState().deviceId;
  if (!state.device_id || state.device_id === me || !state.track_id) return;
  if (usePlayerStore.getState().queue.some((e) => e.track.id === state.track_id)) return;
  if (followTimer) clearTimeout(followTimer);
  followTimer = setTimeout(() => {
    followTimer = null;
    if (usePlayerStore.getState().isPlaying) return;
    const latest = useConnectStore.getState().state;
    void reloadServerQueue({ trackId: latest?.track_id ?? null });
  }, 1_500);
}

/** Another device plays now. The play here isn't a skip: it may go on there (Phase 43). */
function pauseLocal(): void {
  const player = usePlayerStore.getState();
  handOverPlay();
  if (player.isPlaying) player.pause();
}

function executeCommand(action: string, value: unknown): void {
  const player = usePlayerStore.getState();
  switch (action) {
    case "play":
      player.play();
      break;
    case "pause":
      player.pause();
      break;
    case "toggle":
      player.togglePlay();
      break;
    case "next":
      player.next();
      break;
    case "previous":
      player.previous();
      break;
    case "seek":
      if (typeof value === "number") player.seek(value / 1000);
      break;
    case "volume":
      if (typeof value === "number") player.setVolume(value);
      break;
    case "shuffle":
      if (typeof value === "boolean" && value !== player.shuffle) player.toggleShuffle();
      break;
    case "repeat":
      if (value === "off" || value === "all" || value === "one") player.setRepeat(value as RepeatMode);
      break;
  }
}

/** Playback moves to this device: load the server queue, continue where the other device was. */
async function takeOver(event: Extract<ServerEvent, { type: "transfer" }>): Promise<void> {
  const connect = useConnectStore.getState();
  const state = event.state;
  const now = Date.now();
  const validAt = state && connect.state?.updated_at === state.updated_at ? connect.stateAt : stateValidAt(state, now, false);
  const positionMs = state ? Math.round(interpolatePosition(state, validAt, now)) : undefined;
  // Playback moves here: this device's index goes back to the server (following another device writes nothing).
  const source = state?.source_kind ? { kind: state.source_kind as PlaySourceKind, ...(state.source_ref ? { ref: state.source_ref } : {}) } : null;
  const loaded = await reloadServerQueue({ trackId: state?.track_id ?? null, positionMs, claim: true, source });
  if (!loaded) {
    toast.error("Couldn’t load the queue to continue playback here. Try again.");
    return;
  }
  expectPlay({ id: state?.play_id, trackId: state?.track_id, position: (positionMs ?? 0) / 1000 });
  if (!event.play) return;
  let blocked = false;
  const onBlocked = () => {
    blocked = true;
  };
  window.addEventListener(AUTOPLAY_BLOCKED_EVENT, onBlocked);
  usePlayerStore.getState().play();
  window.setTimeout(() => {
    window.removeEventListener(AUTOPLAY_BLOCKED_EVENT, onBlocked);
    if (blocked) {
      const words = deviceWords(inDesktopApp());
      toast.info(`Playback moved to ${words.where}. Press play to start: ${words.desktop ? "the app" : "the browser"} needs a click first.`);
    }
  }, 2_000);
}

function handleEvent(client: ConnectClient, event: ServerEvent, queryClient: QueryClient, reportNow: () => void): void {
  const me = useConnectStore.getState().deviceId;
  switch (event.type) {
    case "hello":
    case "devices":
      queryClient.setQueryData<ItemList<Device>>(queryKeys.devices, { items: event.devices });
      if (event.type === "hello" && client.isPlaybackTab()) reportNow();
      break;
    case "active":
      // Another device started playing: this one stops (every tab, in case two were playing).
      if (event.device_id && event.device_id !== me) pauseLocal();
      break;
    case "transfer":
      if (event.device_id === me) {
        if (client.isPlaybackTab()) void takeOver(event);
      } else {
        pauseLocal();
      }
      break;
    case "command":
      if (client.isPlaybackTab()) executeCommand(event.action, event.value);
      break;
    case "visualizer":
      // A workflow's command for the Visualizer (Phase 44): the tab that plays does it and says what became of it.
      if (client.isPlaybackTab()) void runVizCommand(event).then((result) => client.send({ type: "visualizer", id: event.id, result }));
      break;
    case "state":
      if (client.isPlaybackTab()) followRemoteQueue(event.state);
      break;
    case "notification":
      // Every tab gets this (the leader relays it), so each bell updates.
      applyLiveNotification(queryClient, event.notification, event.unread);
      break;
    case "error":
      if (event.code === "device_offline" || event.code === "unknown_device") toast.error(event.message);
      break;
    default:
      break;
  }
}

/** Runs Sonara Connect while a listener who may stream is signed in (mounted once in the app shell). */
export function ConnectBridge() {
  const { user, refetchMe } = useAuth();
  const queryClient = useQueryClient();
  const userId = user?.id ?? null;
  const canStream = hasPermission(user, "library.stream");
  const refetchRef = useRef(refetchMe);
  useEffect(() => {
    refetchRef.current = refetchMe;
  }, [refetchMe]);

  useEffect(() => {
    if (!userId || !canStream) return;
    let client: ConnectClient | null = null;
    let everReported = false;
    const scheduler = new ReportScheduler(() => {
      if (!client || !client.isPlaybackTab()) return;
      const state = localState();
      if (!state && !everReported) return;
      if (client.send({ type: "state", state: state ?? { track_id: null, playing: false } })) everReported = true;
    });
    client = new ConnectClient(
      userId,
      {
        onEvent: (event) => handleEvent(client!, event, queryClient, () => scheduler.flush()),
        onSignedOut: () => refetchRef.current(),
      },
      describeThisDevice,
    );
    client.start();
    reportLocalNow = () => scheduler.flush();
    reregister = () => client?.reregister();

    // Report play, pause, seeks, track changes, shuffle, repeat and volume (never every time update).
    const unsubscribe = usePlayerStore.subscribe((s, prev) => {
      if (s.isPlaying && !prev.isPlaying) client?.claimPlayback();
      const trackChanged = selectCurrentEntry(s)?.track.id !== selectCurrentEntry(prev)?.track.id;
      if (
        trackChanged ||
        s.isPlaying !== prev.isPlaying ||
        s.seekRequest !== prev.seekRequest ||
        s.shuffle !== prev.shuffle ||
        s.repeat !== prev.repeat ||
        s.volume !== prev.volume ||
        s.muted !== prev.muted ||
        (prev.duration === 0 && s.duration > 0)
      ) {
        scheduler.changed();
      }
    });
    const heartbeat = window.setInterval(() => {
      if (usePlayerStore.getState().isPlaying) scheduler.heartbeat();
    }, HEARTBEAT_INTERVAL_MS / 4);

    return () => {
      unsubscribe();
      window.clearInterval(heartbeat);
      scheduler.stop();
      reportLocalNow = null;
      reregister = null;
      if (followTimer) clearTimeout(followTimer);
      followTimer = null;
      client?.stop();
      client = null;
    };
  }, [userId, canStream, queryClient]);

  return null;
}
