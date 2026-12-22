/**
 * Sonara Visualizer (Phase 44): whether this screen may show the person's music. The socket's server checks the same, but a
 * display in the player's own browser hears it over a BroadcastChannel and never asks the server, so the page asks first,
 * and again whenever the settings change.
 * Not desktop-synced; no `next/*` imports.
 */
import type { User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import type { VizCapabilities, VizSettingsAnswer } from "../types";

export type DisplayAccess =
  | "loading"
  | "signed_out"
  /** The account can't play music. */
  | "no_stream"
  /** The account can't use displays (`visualizer.use`), or it's a demo guest's without it. */
  | "no_use"
  | "off_server"
  | "off_person"
  /** The server's switch "Displays". */
  | "displays_server"
  /** The person's own "Other screens may follow my player". */
  | "displays_person"
  | "error"
  | "ok";

export interface AccessFacts {
  /** Undefined while loading, null when signed out. */
  user: Pick<User, "permissions"> | null | undefined;
  settings: VizSettingsAnswer | undefined;
  settingsError?: unknown;
  capabilities: Pick<VizCapabilities, "displays"> | undefined;
  capabilitiesError?: unknown;
}

export function displayAccess(facts: AccessFacts): DisplayAccess {
  const { user, settings, capabilities } = facts;
  if (user === undefined) return "loading";
  if (user === null) return "signed_out";
  if (!hasPermission(user, "library.stream")) return "no_stream";
  if (!hasPermission(user, "visualizer.use")) return "no_use";
  if (!settings) return facts.settingsError ? "error" : "loading";
  if (!settings.server_enabled) return "off_server";
  if (!settings.settings.enabled) return "off_person";
  if (!settings.settings.privacy.displays) return "displays_person";
  if (!capabilities) return facts.capabilitiesError ? "error" : "loading";
  return capabilities.displays ? "ok" : "displays_server";
}

/** What the screen says instead of a picture, and what one can do about it. */
export function accessWords(access: Exclude<DisplayAccess, "ok" | "loading">, manager: boolean): { title: string; detail: string; action: "sign_in" | "settings" | "server" | "retry" | null } {
  switch (access) {
    case "signed_out":
      return { title: "Signed out", detail: "Sign in on this screen to show the music you play.", action: "sign_in" };
    case "no_stream":
      return { title: "Not for this account", detail: "This account can’t play music, so there is nothing to follow. An administrator can change that.", action: null };
    case "no_use":
      return { title: "Not for this account", detail: "Other screens are for accounts that may use the Visualizer’s displays. An administrator can change that.", action: null };
    case "off_server":
      return { title: "The visualizer is off on this server", detail: manager ? "Turn it on for everyone in the server’s settings." : "An administrator can turn it on again.", action: manager ? "server" : null };
    case "off_person":
      return { title: "You turned the visualizer off", detail: "Turn it on in the Visualizer’s settings to use this screen.", action: "settings" };
    case "displays_person":
      return { title: "Other screens may not follow your player", detail: "“Other screens may follow my player” is off. Switch it on under Displays and overlays in the Visualizer.", action: "settings" };
    case "displays_server":
      return { title: "Displays are switched off on this server", detail: manager ? "Switch them on in the server’s Visualizer settings." : "An administrator can switch them on.", action: manager ? "server" : null };
    case "error":
      return { title: "Couldn’t reach Sonara", detail: "Check the connection of this screen.", action: "retry" };
  }
}
