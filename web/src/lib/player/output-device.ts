import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";
import { safeStorage } from "@/lib/utils/safe-storage";

/** An audio output (speakers, headphones, an interface) this device can play on. */
export interface AudioOutput {
  id: string;
  label: string;
}

interface OutputDeviceState {
  /** The chosen output's id; null plays on the system's default output. */
  deviceId: string | null;
  /** Its name when it was chosen, to say which one is meant while it's unplugged. */
  label: string | null;
  setDevice: (output: AudioOutput | null) => void;
}

/** Where this device's player sounds. Kept on the device, not in the account: each computer has its own speakers. */
export const useOutputDevice = create<OutputDeviceState>()(
  persist(
    (set) => ({
      deviceId: null,
      label: null,
      setDevice: (output) => set({ deviceId: output?.id ?? null, label: output?.label ?? null }),
    }),
    {
      name: "sonara.output-device",
      version: 1,
      storage: createJSONStorage(() => safeStorage),
      // Rehydrated by the AudioEngine on the client, like the player store.
      skipHydration: true,
      partialize: ({ deviceId, label }) => ({ deviceId, label }),
    },
  ),
);

/** Whether the player can be sent to another output here (Chromium-based browsers and the desktop app). */
export function canChooseOutput(): boolean {
  return typeof window !== "undefined" && typeof HTMLMediaElement !== "undefined" && "setSinkId" in HTMLMediaElement.prototype && Boolean(navigator.mediaDevices?.enumerateDevices);
}

/**
 * The outputs the system names, without its "Default" and "Communications" aliases. Empty when the browser hides
 * them (it shows outputs only once the site may use them).
 */
export function audioOutputs(devices: Pick<MediaDeviceInfo, "kind" | "deviceId" | "label">[]): AudioOutput[] {
  return devices
    .filter((d) => d.kind === "audiooutput" && d.deviceId && d.deviceId !== "default" && d.deviceId !== "communications" && d.label)
    .map((d) => ({ id: d.deviceId, label: d.label }));
}

export async function listAudioOutputs(): Promise<AudioOutput[]> {
  if (!canChooseOutput()) return [];
  try {
    return audioOutputs(await navigator.mediaDevices.enumerateDevices());
  } catch {
    return [];
  }
}

type Sinkable = { setSinkId: (id: string) => Promise<void> };
const sinkable = (target: unknown): target is Sinkable => typeof (target as Partial<Sinkable> | null)?.setSinkId === "function";

/**
 * Sends the given targets (the audio elements and, when the sound goes through Web Audio, its context) to the
 * output. When the output can't be used (unplugged), they go to the default output; the choice is kept, so the
 * player returns to it once it's back.
 */
export async function routeToOutput(targets: unknown[], deviceId: string | null): Promise<boolean> {
  const sinks = targets.filter(sinkable);
  try {
    await Promise.all(sinks.map((t) => t.setSinkId(deviceId ?? "")));
    return true;
  } catch {
    if (deviceId) await Promise.all(sinks.map((t) => t.setSinkId("").catch(() => undefined)));
    return false;
  }
}
