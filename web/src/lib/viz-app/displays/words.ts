/**
 * Sonara Visualizer (Phase 44): words of the Displays and overlays page.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Tone } from "@/components/ui/tone-badge";
import type { Overlay } from "./types";

/** The page of another screen. */
export const DISPLAY_PATH = "/visualizer-display";
/** The section of displays and overlays in the visualizer's center. */
export const DISPLAYS_PAGE = "/visualizer/displays";

/** What a picture rests on, as the server says it (`basis`). */
export function basisWords(basis: string): string {
  switch (basis) {
    case "measured":
      return "Live";
    case "stored":
      return "Stored analysis";
    case "estimated":
      return "Estimated";
    default:
      return "Not reacting";
  }
}

const REASONS: Record<NonNullable<Overlay["reason"]>, string> = {
  server: "overlays are switched off on this server",
  person: "you switched overlays off",
  permission: "your account may not use them now",
  recovery: "it came back with a restored backup: make a new address",
};

export function overlayStateWords(overlay: Pick<Overlay, "state" | "reason" | "connected">): { label: string; tone: Tone; detail: string | null } {
  if (overlay.state === "revoked") return { label: "Address taken back", tone: "bad", detail: REASONS.recovery };
  if (overlay.state === "off") return { label: "Off", tone: "warning", detail: overlay.reason ? REASONS[overlay.reason] : null };
  return { label: overlay.connected > 0 ? "In use" : "Ready", tone: overlay.connected > 0 ? "good" : "neutral", detail: null };
}

/** "3 minutes ago", "since 14:05". */
export function sinceWords(iso: string, now: number = Date.now()): string {
  const at = Date.parse(iso);
  if (!Number.isFinite(at)) return "a moment ago";
  const minutes = Math.round((now - at) / 60_000);
  if (minutes < 1) return "a moment ago";
  if (minutes < 60) return minutes === 1 ? "a minute ago" : `${minutes} minutes ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return hours === 1 ? "an hour ago" : `${hours} hours ago`;
  return `on ${new Date(at).toLocaleDateString()}`;
}
