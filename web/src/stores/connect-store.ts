import { create } from "zustand";
import type { ConnectState, Device } from "@/lib/api/types";
import { stateValidAt, type ClientMessage, type Snapshot } from "@/lib/connect/protocol";

/**
 * - `off`: Connect isn't running (signed out, or no streaming permission).
 * - `registering`: registering this browser as a device.
 * - `connecting`, `connected`: the socket.
 * - `retrying`: the socket closed; another attempt is due at `retryAt`.
 * - `unavailable`: Connect can't be used (see `problem`).
 */
export type LinkStatus = "off" | "registering" | "connecting" | "connected" | "retrying" | "unavailable";

export interface ConnectData {
  deviceId: string | null;
  status: LinkStatus;
  retryAt: number | null;
  problem: string | null;
  devices: Device[];
  activeDeviceId: string | null;
  /** The last reported playback state (any device). */
  state: ConnectState | null;
  /** Local time `state.position_ms` was valid at. */
  stateAt: number;
  /** The browser tab that plays for this device (the one that last started playback). */
  ownerTabId: string | null;
}

interface ConnectActions {
  setDeviceId: (id: string | null) => void;
  setLink: (status: LinkStatus, extra?: { retryAt?: number | null; problem?: string | null }) => void;
  applySnapshot: (snapshot: Snapshot) => void;
  applyState: (state: ConnectState | null, live: boolean) => void;
  setActive: (deviceId: string | null) => void;
  /** Optimistic update after sending a command; the device's next report replaces it. */
  patchState: (patch: Partial<ConnectState>) => void;
  setOwnerTab: (tabId: string | null) => void;
  /** Copies the leader tab's view into a newly opened tab. */
  hydrate: (data: Partial<ConnectData>) => void;
  reset: () => void;
}

const initial: ConnectData = {
  deviceId: null,
  status: "off",
  retryAt: null,
  problem: null,
  devices: [],
  activeDeviceId: null,
  state: null,
  stateAt: 0,
  ownerTabId: null,
};

export const useConnectStore = create<ConnectData & ConnectActions>()((set, get) => ({
  ...initial,
  setDeviceId: (deviceId) => set({ deviceId }),
  setLink: (status, extra = {}) => set({ status, retryAt: extra.retryAt ?? null, problem: extra.problem ?? null }),
  applySnapshot: (snapshot) => {
    set({ devices: snapshot.devices, activeDeviceId: snapshot.active_device_id });
    get().applyState(snapshot.state, false);
  },
  applyState: (state, live) => {
    const previous = get();
    const same = Boolean(state && previous.state && state.updated_at && state.updated_at === previous.state.updated_at && state.device_id === previous.state.device_id);
    if (same) return;
    set({ state, stateAt: stateValidAt(state, Date.now(), live) });
  },
  setActive: (activeDeviceId) =>
    set((s) => ({ activeDeviceId, devices: s.devices.map((d) => ({ ...d, active: d.id === activeDeviceId })) })),
  patchState: (patch) =>
    set((s) => {
      if (!s.state) return {};
      const now = Date.now();
      // Keep the interpolated position as the new base so the clock doesn't jump.
      const position = s.state.playing ? (s.state.position_ms ?? 0) + Math.max(0, now - s.stateAt) : (s.state.position_ms ?? 0);
      return { state: { ...s.state, position_ms: Math.round(position), ...patch }, stateAt: now };
    }),
  setOwnerTab: (ownerTabId) => set({ ownerTabId }),
  hydrate: (data) => set(data),
  reset: () => set(initial),
}));

/** Another online device that is playing (or holds playback) for this listener. */
export function selectRemoteDevice(s: ConnectData): Device | null {
  if (s.status !== "connected" || !s.activeDeviceId || s.activeDeviceId === s.deviceId) return null;
  return s.devices.find((d) => d.id === s.activeDeviceId && d.online) ?? null;
}

/** The remote device's last reported state. */
export function selectRemoteState(s: ConnectData): ConnectState | null {
  const remote = selectRemoteDevice(s);
  return remote && s.state?.device_id === remote.id ? s.state : null;
}

let sender: ((message: ClientMessage) => boolean) | null = null;

/** Registered by the Connect client; returns false when the message couldn't be sent. */
export function setConnectSender(fn: ((message: ClientMessage) => boolean) | null): void {
  sender = fn;
}

export function sendConnect(message: ClientMessage): boolean {
  return sender ? sender(message) : false;
}
