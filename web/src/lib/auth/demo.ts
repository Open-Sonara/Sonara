/**
 * Demo mode (Phase 26, API.md "Demo mode"): a public demo server gives each visitor a temporary guest account.
 * What guests can't do stays visible but disabled with this reason; the server refuses it anyway
 * (`403 demo_restricted` with `details.feature`).
 */
import { isApiError } from "@/lib/api/errors";
import type { DemoFeatures, MeResponse } from "@/lib/api/types";

/** The reason shown next to a control a guest can't use. */
export const DEMO_REASON = "Not available in the demo";

/** Feature keys of `features.demo.restricted` (and `details.feature` of `403 demo_restricted`). */
export type DemoFeature =
  | "uploads"
  | "file_downloads"
  | "acquisition"
  | "outbound"
  | "public_sharing"
  | "account"
  | "paid_services"
  | "shared_changes"
  | "automations"
  | "migration"
  | "vault"
  | "lights";

/** The demo state for a signed-in guest; null for everyone else (demo mode off, or the operator's own accounts). */
export function guestDemo(features: MeResponse["features"] | null | undefined): DemoFeatures | null {
  const demo = features?.demo;
  return demo?.guest ? demo : null;
}

/** `DEMO_REASON` when a guest can't use `feature`, otherwise null. */
export function demoRestriction(features: MeResponse["features"] | null | undefined, feature: DemoFeature): string | null {
  const demo = guestDemo(features);
  return demo && Object.hasOwn(demo.restricted ?? {}, feature) ? DEMO_REASON : null;
}

/** Whether an API error is a refusal for demo guests. */
export function isDemoRestricted(error: unknown): boolean {
  return isApiError(error) && error.code === "demo_restricted";
}

/** "2 h 41 min", "41 min", "less than a minute" until `expiresAt` (null once it has passed or without a date). */
export function demoTimeLeft(expiresAt: string | null, now: number): string | null {
  if (!expiresAt) return null;
  const ms = Date.parse(expiresAt) - now;
  if (!Number.isFinite(ms) || ms <= 0) return null;
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return "less than a minute";
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours === 0) return `${rest} min`;
  return rest === 0 ? `${hours} h` : `${hours} h ${rest} min`;
}

/** The clock time the guest is removed at, e.g. "4:35 PM" (with the date when it isn't today). */
export function demoEndTime(expiresAt: string, now: number, locale?: string): string {
  const end = new Date(expiresAt);
  const sameDay = end.toDateString() === new Date(now).toDateString();
  return end.toLocaleString(locale, sameDay ? { hour: "numeric", minute: "2-digit" } : { weekday: "short", hour: "numeric", minute: "2-digit" });
}

/** The sign-in page's note after a demo ends (`/login?demo=ended`). */
export const DEMO_ENDED_PATH = "/login?demo=ended";
