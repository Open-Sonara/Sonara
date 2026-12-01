/**
 * Phase 34: Storage → Streaming. Local networks (network-aware routing) and stored streaming variant profiles: parsing,
 * client-side validation (the server stays authoritative) and the per-profile counts line.
 */
import type { FieldErrors } from "@/lib/utils/validation";
import type { StorageStreamingSettings, VariantsOverview } from "./types";

const IPV4_CIDR = /^(\d{1,3})(\.\d{1,3}){3}(\/\d{1,2})?$/;
const IPV6_CIDR = /^[0-9a-f:]+(\/\d{1,3})?$/i;

/** One network per line (commas work too); blank lines dropped, repeats removed. */
export function networksFromText(text: string): string[] {
  const out: string[] = [];
  for (const raw of text.split(/[\n,]/)) {
    const value = raw.trim();
    if (value && !out.includes(value)) out.push(value);
  }
  return out;
}

/** Whether a value looks like an IPv4 or IPv6 network in CIDR (or a single address). The server checks it properly. */
export function looksLikeNetwork(value: string): boolean {
  if (IPV4_CIDR.test(value)) {
    const [address, prefix] = value.split("/");
    if (address.split(".").some((o) => Number(o) > 255)) return false;
    return prefix === undefined || Number(prefix) <= 32;
  }
  if (value.includes(":") && IPV6_CIDR.test(value)) {
    const prefix = value.split("/")[1];
    return prefix === undefined || Number(prefix) <= 128;
  }
  return false;
}

export function validateStreamingSettings(value: StorageStreamingSettings): FieldErrors {
  const errors: FieldErrors = {};
  const bad = value.local_networks.filter((n) => !looksLikeNetwork(n));
  if (bad.length) errors.local_networks = `Not a network: ${bad.join(", ")}. Use CIDR, such as 192.168.0.0/16.`;
  if (!Number.isInteger(value.variant_daily_limit) || value.variant_daily_limit < 1 || value.variant_daily_limit > 100_000) errors.variant_daily_limit = "Use 1–100,000.";
  const keys = new Set<string>();
  const qualities = new Set<string>();
  value.variant_profiles.forEach((p, i) => {
    const prefix = `variant_profiles.${i}`;
    if (!/^[a-z0-9_]{1,32}$/.test(p.key)) errors[`${prefix}.key`] = "1–32 lower-case letters, digits or _.";
    else if (keys.has(p.key)) errors[`${prefix}.key`] = "Another profile has this key.";
    keys.add(p.key);
    if (!p.label.trim()) errors[`${prefix}.label`] = "Give the profile a name.";
    if (!Number.isInteger(p.bitrate_kbps) || p.bitrate_kbps < 32 || p.bitrate_kbps > 512) errors[`${prefix}.bitrate_kbps`] = "Use 32–512 kbps.";
    if (p.enabled && p.quality) {
      if (qualities.has(p.quality)) errors[`${prefix}.quality`] = "Another profile in use serves this quality.";
      qualities.add(p.quality);
    }
  });
  return errors;
}

/** "12 stored · 3 waiting · 1 failed", or "None made yet". */
export function variantCounts(stats: Pick<VariantsOverview["profiles"][number], "counts"> | undefined): string {
  const c = stats?.counts ?? {};
  const parts: string[] = [];
  const fmt = (n: number) => n.toLocaleString("en-US");
  if (c.present) parts.push(`${fmt(c.present)} stored`);
  const waiting = (c.pending ?? 0) + (c.generating ?? 0);
  if (waiting) parts.push(`${fmt(waiting)} waiting`);
  if (c.outdated) parts.push(`${fmt(c.outdated)} outdated`);
  if (c.failed) parts.push(`${fmt(c.failed)} failed`);
  return parts.length ? parts.join(" · ") : "None made yet";
}
