import type { LyricsProvider, LyricsSettings } from "@/lib/api/types";
import type { FieldErrors } from "@/lib/utils/validation";

/** Every lyrics source, in the server's default order (Phase 33). */
export const LYRICS_PROVIDERS: LyricsProvider[] = ["embedded", "sidecar", "lrclib", "lrcred", "retimed"];

export const PROVIDER_LABELS: Record<LyricsProvider, { label: string; description: string }> = {
  embedded: { label: "The file’s tags", description: "Lyrics written into the audio file." },
  sidecar: { label: "The .lrc file", description: "An .lrc file next to the audio file." },
  lrclib: { label: "LRCLIB", description: "The free lrclib.net database (when lookups are on)." },
  lrcred: { label: "lrc.red", description: "The lrc.red catalog (when it’s turned on below)." },
  retimed: {
    label: "The original’s lyrics, retimed",
    description: "For a nightcore, sped up or slowed edit: its original’s lyrics, retimed to it. Approximate, so last by default.",
  },
};

/** The order with every source once: unknown entries dropped, missing ones added at the end (as the server does). */
export function fullOrder(order: readonly string[] | null | undefined): LyricsProvider[] {
  const known = new Set<string>(LYRICS_PROVIDERS);
  const seen = new Set<string>();
  const out: LyricsProvider[] = [];
  for (const p of order ?? []) {
    if (known.has(p) && !seen.has(p)) {
      seen.add(p);
      out.push(p as LyricsProvider);
    }
  }
  return [...out, ...LYRICS_PROVIDERS.filter((p) => !seen.has(p))];
}

/** The order with the source at `index` moved one place up (`-1`) or down (`1`); unchanged at the ends. */
export function moveProvider(order: readonly LyricsProvider[], index: number, delta: -1 | 1): LyricsProvider[] {
  const target = index + delta;
  if (index < 0 || index >= order.length || target < 0 || target >= order.length) return [...order];
  const next = [...order];
  [next[index], next[target]] = [next[target], next[index]];
  return next;
}

/** A plausible email address (the server checks it too). */
export function looksLikeEmail(value: string): boolean {
  return /^[^@\s<>()]+@[^@\s<>()]+\.[^@\s<>()]+$/.test(value.trim()) && value.trim().length <= 200;
}

/** Client-side checks matching the server's: lrc.red asks every app for a contact email address. */
export function lyricsSettingsProblems(v: Pick<LyricsSettings, "lrcred_enabled" | "lrcred_contact">): FieldErrors {
  const errors: FieldErrors = {};
  const contact = (v.lrcred_contact ?? "").trim();
  if (contact && !looksLikeEmail(contact)) errors.lrcred_contact = "Enter an email address lrc.red can reach you at.";
  else if (v.lrcred_enabled && !contact) errors.lrcred_contact = "lrc.red asks every app for a contact email address; enter one first.";
  return errors;
}
