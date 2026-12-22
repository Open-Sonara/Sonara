/**
 * Sonara Visualizer (Phase 44): lights in words: kinds, states, how they follow the music, and what the server said.
 * Not desktop-synced; no `next/*` imports.
 */
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { DeviceStatus, LightKind, LightSession, LightSettings, LightsAnswer } from "./types";

export const KIND_WORDS: Record<LightKind, { label: string; address: string; help: string }> = {
  wled: { label: "WLED", address: "http://192.168.1.50", help: "An LED strip or matrix with WLED, in your own network." },
  home_assistant: { label: "Home Assistant", address: "https://homeassistant.local:8123", help: "Lamps Home Assistant has, with a long-lived access token of its own." },
  hue: { label: "Philips Hue", address: "192.168.1.20", help: "A Hue bridge in your network, paired by pressing its button. Its lamps, rooms and zones follow the mood with slow fades (Hue entertainment mode isn’t used)." },
  openrgb: { label: "OpenRGB", address: "192.168.1.30:6742", help: "The lights of a computer (keyboard, case, memory) through OpenRGB’s server, in your own network." },
};

export const KINDS: LightKind[] = ["wled", "home_assistant", "hue", "openrgb"];

export type Tone = "good" | "warning" | "bad" | "neutral";

export const STATUS_WORDS: Record<DeviceStatus, { label: string; tone: Tone }> = {
  unchecked: { label: "Not checked yet", tone: "neutral" },
  ok: { label: "Works", tone: "good" },
  unreachable: { label: "Can’t be reached", tone: "bad" },
  refused: { label: "Refused", tone: "bad" },
  failing: { label: "Fails now and then", tone: "warning" },
  paused: { label: "Paused after failures", tone: "warning" },
};

export const SESSION_LIGHT_WORDS: Record<LightSession["lights"][number]["status"], string> = {
  starting: "Starting",
  on: "On",
  retrying: "Trying again",
  paused: "Paused: it failed",
  resting: "Resting while nothing plays",
  in_use: "Somebody else’s music has it",
};

export const STATE_WORDS: Record<LightSession["state"], string> = {
  playing: "They follow the music",
  paused: "The music is paused",
  resting: "Nothing plays: they rest",
  waiting: "Waiting for the player",
};

export const BASIS_WORDS: Record<NonNullable<LightSession["basis"]>, string> = {
  live: "Live: from what the player hears",
  stored: "From the song’s stored analysis (the player isn’t sending what it hears)",
  calm: "Calm: only the song’s colors, slowly",
};

export const ENDED_WORDS: Record<string, string> = {
  stopped: "You switched them off.",
  player_gone: "The player wasn’t heard of for a minute.",
  idle: "Nothing played for a quarter of an hour.",
  lights_off: "Lights were switched off on this server.",
  recovery: "The server is in recovery mode.",
  none: "No light is open to you any more.",
  person: "You turned the Visualizer off.",
  account: "Your account changed.",
  in_use: "Somebody else’s music took them.",
  server: "The server stopped.",
  restarted: "The server started again.",
  failed: "They stopped working.",
};

export const SHOW_WORDS: Record<LightSettings["show"], { label: string; help: string }> = {
  whole: { label: "All alike", help: "Every lamp shows the same color, with the mood of the song." },
  sides: { label: "Left and right", help: "Lamps on the left follow the left channel, those on the right the right one." },
  bands: { label: "Bass, middle, treble", help: "Each zone follows a part of the sound." },
  gradient: { label: "A gradient", help: "The song’s colors run across the zones." },
};

export const REACT_WORDS: Record<LightSettings["react"], { label: string; help: string }> = {
  calm: { label: "Calm", help: "Slow, with the song’s mood" },
  energy: { label: "With the energy", help: "Brighter when the music is louder" },
  beat: { label: "With the beat", help: "A pulse on beats, where the light is fast enough and pulses are allowed" },
};

export const PAUSE_WORDS: Record<LightSettings["on_pause"], string> = {
  dim: "Dim them",
  hold: "Keep the last color",
  restore: "Put them back as they were",
};

/** What a session call answered, as a sentence (409 with a reason, `busy` while an earlier switch still runs). */
export function lightsError(error: unknown, fallback = "Couldn’t switch the lights."): string {
  if (isApiError(error)) {
    const reason = typeof error.details?.reason === "string" ? error.details.reason : error.code;
    switch (reason) {
      case "busy":
        return "Still switching the lights. Try again in a moment.";
      case "in_use":
        return "Somebody else’s music has all of them now.";
      case "none":
        return "No light is open to you.";
      case "lights_off":
        return "Lights are switched off on this server.";
      case "recovery":
        return "The server is in recovery mode: no light is contacted.";
    }
  }
  return errorMessage(error, fallback);
}

/** Why there's nothing to switch, or null when there is. */
export function lightsAbsent(answer: Pick<LightsAnswer, "enabled" | "reason" | "lights">): string | null {
  if (!answer.enabled) return answer.reason === "recovery" ? "The server is in recovery mode: no light is contacted." : "Lights are switched off on this server.";
  if (!answer.lights.length) return "No light is open to you. An administrator can add lights and say who may use them.";
  return null;
}

/** Whether an address of Home Assistant goes over the network unencrypted: one with http://, or one without a scheme, which
 * the server reaches over http (port 8123 when none is given). */
export function plainHttp(kind: LightKind, address: string): boolean {
  const text = address.trim();
  return kind === "home_assistant" && text !== "" && (/^http:\/\//i.test(text) || !text.includes("://"));
}
