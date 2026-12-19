/**
 * Sonara Insights (Phase 43), W2: words and choices of the pages about taste. The server writes the sentences about somebody's
 * music; here is only what stands beside them, with the same rules: about the music, never about the person.
 * Not desktop-synced; no `next/*` imports.
 */
import { formatValue } from "../chart";
import type { Coverage } from "../types";
import type { Holds, JudgedMonth, Shift, SoundAsk, TasteEvolution, Trait } from "./types";
import { listed, said } from "./words";

export type TasteViewKey = "profile" | "changes" | "diversity" | "sound" | "versions";

export const TASTE_VIEWS: readonly { key: TasteViewKey; label: string; href: string }[] = [
  { key: "profile", label: "Overview", href: "/insights/taste" },
  { key: "changes", label: "What changed", href: "/insights/taste/changes" },
  { key: "diversity", label: "Variety", href: "/insights/taste/diversity" },
  { key: "sound", label: "Sound", href: "/insights/taste/sound" },
  { key: "versions", label: "Versions", href: "/insights/taste/versions" },
];

/** What can't be said yet, with the reason the server gives; traits with the same reason stand together. */
export function unknownTraits(traits: readonly Trait[]): { labels: string; reason: string }[] {
  const reasons = new Map<string, string[]>();
  for (const t of traits) {
    if (t.enough_data) continue;
    const reason = said(t.sentence).replace(/^Not enough data: /, "");
    reasons.set(reason, [...(reasons.get(reason) ?? []), t.label]);
  }
  return [...reasons].map(([reason, labels]) => ({ labels: listed(labels.map((l, i) => (i ? l[0].toLowerCase() + l.slice(1) : l))), reason }));
}

export const HOLDS: Record<Holds, string> = { lasting: "Lasting", recent: "May be temporary" };
/** The server's reason after that word, which its sentence begins with again ("That may be temporary: it takes…"). */
export const becauseText = (because: string | null): string | null => because?.replace(/^That may be temporary: (.)/, (_, c: string) => c.toUpperCase()) ?? null;

/** "January 2026: 0%, February 2026: 40%", what a change was judged by; months with too few plays say so. */
export function monthsText(months: readonly JudgedMonth[], unit: string): string {
  return months.map((m) => `${m.label}: ${m.value === null ? "too few plays" : formatValue(m.value, unit)}`).join(", ");
}

const KINDS = ["genres", "subgenres", "decades", "languages", "version_types"] as const;
export const SHIFT_KINDS: Record<(typeof KINDS)[number], string> = { genres: "Genre", subgenres: "Style", decades: "Decade", languages: "Language", version_types: "Kind of recording" };

/** Changes of what was played (not of who played it), the largest first, with what each is about. */
export function musicShifts(data: TasteEvolution): (Shift & { kind: string })[] {
  return KINDS.flatMap((kind) => data.shifts[kind].map((s) => ({ ...s, kind: SHIFT_KINDS[kind] }))).sort((a, b) => Math.abs(b.change) - Math.abs(a.change));
}

/** How many changes there are, and how many of them hold. */
export function shiftCounts(data: TasteEvolution): { lasting: number; recent: number } {
  const all: (Holds | null | undefined)[] = [
    ...data.artists.emerging.map((s) => s.holds),
    ...data.artists.declining.map((s) => s.holds),
    ...musicShifts(data).map((s) => s.holds),
    ...data.sound.map((s) => (s.sentence ? s.holds : null)),
    data.discovery?.sentence ? data.discovery.holds : null,
  ];
  return { lasting: all.filter((h) => h === "lasting").length, recent: all.filter((h) => h === "recent").length };
}

const KNOWN: Record<string, string> = { artists: "Artists", albums: "Albums", genres: "Genres", subgenres: "Styles", decades: "Decades", languages: "Languages", version_types: "Kinds of recordings", works: "Other recordings of a song", keys: "Keys", moods: "Moods", activities: "Activities" };

/** How much is known about what, for the notes at the end of a page. What nothing is known about has no numbers there either. */
export function namedCoverage(coverage: readonly Coverage[], only: readonly string[] = Object.keys(KNOWN)): (Coverage & { label: string })[] {
  return coverage.flatMap((c) => (only.includes(c.key) && KNOWN[c.key] && c.known > 0 ? [{ ...c, label: KNOWN[c.key] }] : []));
}

// --- songs by their sound ------------------------------------------------------------------------------------------------

/** Camelot keys, as DJs write them: 1A to 12A are minor, 1B to 12B major. */
export const KEYS: readonly string[] = Array.from({ length: 12 }, (_, i) => [`${i + 1}A`, `${i + 1}B`]).flat();
const KEY_NAMES: Record<string, string> = {
  "1A": "A♭ minor", "2A": "E♭ minor", "3A": "B♭ minor", "4A": "F minor", "5A": "C minor", "6A": "G minor", "7A": "D minor", "8A": "A minor", "9A": "E minor", "10A": "B minor", "11A": "F♯ minor", "12A": "D♭ minor",
  "1B": "B major", "2B": "F♯ major", "3B": "D♭ major", "4B": "A♭ major", "5B": "E♭ major", "6B": "B♭ major", "7B": "F major", "8B": "C major", "9B": "G major", "10B": "D major", "11B": "A major", "12B": "E major",
}; // prettier-ignore

/** "A minor · 8A", as a track's analysis writes it. */
export function keyName(key: string): string {
  return KEY_NAMES[key] ? `${KEY_NAMES[key]} · ${key}` : key;
}

export const ENERGY_LEVELS = ["low", "medium", "high"] as const;
export const ENERGY_LABELS: Record<(typeof ENERGY_LEVELS)[number], string> = { low: "Low", medium: "Medium", high: "High" };

const number = (text: string | null, low: number, high: number): number | undefined => {
  const n = text === null || text.trim() === "" ? NaN : Number(text);
  return Number.isFinite(n) && n >= low && n <= high ? n : undefined;
};

/** The search of the address (`bpm_min`, `bpm_max`, `energy_level`, `danceability_min`, `key`, `mood`); what makes no sense is left out. */
export function soundAsk(get: (name: string) => string | null): SoundAsk {
  const level = ENERGY_LEVELS.find((l) => l === get("energy_level"));
  const key = get("key");
  const mood = get("mood");
  const low = number(get("bpm_min"), 1, 400);
  const high = number(get("bpm_max"), 1, 400);
  const dance = number(get("danceability_min"), 0, 1);
  return {
    ...(low !== undefined ? { bpm_min: low } : {}),
    ...(high !== undefined && !(low !== undefined && high < low) ? { bpm_max: high } : {}),
    ...(level ? { energy_level: level } : {}),
    ...(dance !== undefined ? { danceability_min: dance } : {}),
    ...(key && KEYS.includes(key) ? { key } : {}),
    ...(mood && /^[0-9a-f-]{36}$/i.test(mood) ? { mood } : {}),
  };
}

export const SOUND_PARTS = ["bpm_min", "bpm_max", "energy_level", "danceability_min", "key", "mood"] as const;

/** "Between 140 and 180 BPM, high energy, in A minor · 8A". */
export function soundText(ask: SoundAsk, moodName?: string | null): string {
  const { bpm_min: low, bpm_max: high } = ask;
  const parts = [
    low !== undefined && high !== undefined ? `between ${low} and ${high} BPM` : low !== undefined ? `${low} BPM or faster` : high !== undefined ? `${high} BPM or slower` : null,
    ask.energy_level ? `${ask.energy_level} energy` : null,
    ask.danceability_min !== undefined ? `danceability of ${ask.danceability_min} or more` : null,
    ask.key ? `in ${keyName(ask.key)}` : null,
    ask.mood ? `mood: ${moodName ?? "one you chose"}` : null,
  ].filter((p): p is string => p !== null);
  const text = parts.join(", ");
  return text ? text[0].toUpperCase() + text.slice(1) : "";
}
