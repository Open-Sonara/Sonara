import type { DuplicateAction, DuplicateGroup, DuplicateMember, DuplicateSettings, DuplicateTier, TrackFormat } from "@/lib/api/types";
import { codecName } from "./track-mapping";

export const DUPLICATE_KIND_LABELS: Record<string, string> = {
  exact: "Exact copies",
  identical: "Identical recording",
  same_recording: "Same recording",
  possible: "Possibly the same, not confirmed by sound",
  related: "Related versions",
};

export interface DuplicateTierInfo {
  tier: DuplicateTier;
  label: string;
  description: string;
}

/** The four tiers, as the server defines them. Tier 4 is never merged. */
export const DUPLICATE_TIERS: DuplicateTierInfo[] = [
  { tier: 1, label: "Exact copies", description: "Byte-for-byte identical files (the same checksum)." },
  { tier: 2, label: "Identical recordings", description: "The same recording by sound (Chromaprint fingerprints at least 95% alike), whatever the name, format or bitrate." },
  {
    tier: 3,
    label: "Probable duplicates",
    description: "The same ISRC or MusicBrainz recording, fingerprints that mostly match, or the same title, artist and length with no fingerprint to confirm.",
  },
  { tier: 4, label: "Related versions", description: "Other versions of the same song: live, remix, edit or a different length. Not duplicates, so they can only be dismissed." },
];

export function tierInfo(tier: number): DuplicateTierInfo | undefined {
  return DUPLICATE_TIERS.find((t) => t.tier === tier);
}

/** `?tier=` → 1–4, or null for "every duplicate" (tiers 1–3). */
export function parseTier(value: string | null): DuplicateTier | null {
  const n = Number(value);
  return n === 1 || n === 2 || n === 3 || n === 4 ? n : null;
}

/** Groups in a tier, or in tiers 1–3 when `tier` is null. */
export function tierCount(tiers: Record<string, number> | undefined, tier: DuplicateTier | null): number | undefined {
  if (!tiers) return undefined;
  if (tier !== null) return tiers[String(tier)] ?? 0;
  return [1, 2, 3].reduce((n, t) => n + (tiers[String(t)] ?? 0), 0);
}

/** Related versions (tier 4) can only be dismissed; merging them is refused. */
export function canMerge(group: Pick<DuplicateGroup, "tier" | "status">): boolean {
  return group.status === "open" && group.tier !== 4;
}

export interface DuplicateActionOption {
  value: DuplicateAction;
  label: string;
  description: string;
}

/** Choices for the `duplicates` settings group. Automatic ones only touch tier 1–2 groups. Moving the other copies
 * out is a switch of its own (`move_files`); the older `quarantine` action reads as "Keep the best quality" with it on. */
export const DUPLICATE_ACTIONS: DuplicateActionOption[] = [
  { value: "ask", label: "Ask me", description: "Every duplicate waits on the duplicates page for a person to decide." },
  { value: "keep_both", label: "Keep both", description: "Mark exact copies and identical recordings as not duplicates, and keep every file." },
  { value: "keep_best", label: "Keep the best quality", description: "Merge into the best-quality track (lossless, bit depth, sample rate, bitrate, size)." },
  { value: "keep_original", label: "Keep the original", description: "Merge into the track that was added first." },
  { value: "keep_smallest", label: "Keep the smallest file", description: "Merge into the track with the smallest file, to save space." },
  { value: "prefer_lossless", label: "Prefer lossless", description: "Merge into a lossless track (the earliest added), if there is one." },
  { value: "ignore", label: "Don’t look for duplicates", description: "No duplicate suggestions at all." },
];

/** The rule and the move switch to show, reading `quarantine` as "Keep the best quality" with moving on. */
export function duplicateChoice(s: Pick<DuplicateSettings, "action" | "move_files">): { action: DuplicateAction; moveFiles: boolean } {
  return s.action === "quarantine" ? { action: "keep_best", moveFiles: true } : { action: s.action, moveFiles: s.move_files };
}

export function duplicateKindLabel(kind: string): string {
  return DUPLICATE_KIND_LABELS[kind] ?? kind.replace(/_/g, " ");
}

/** A reason a member was grouped, in plain words. */
export function duplicateReasonLabel(reason: string, similarity: number | null | undefined): string {
  switch (reason) {
    case "checksum":
      return "Identical file (same checksum)";
    case "isrc":
      return "Same ISRC";
    case "musicbrainz":
      return "Same MusicBrainz recording";
    case "fingerprint":
      return typeof similarity === "number" ? `Sounds identical (${Math.round(similarity * 100)}% similar)` : "Sounds identical";
    case "metadata":
      return "Same title, artist and length";
    case "other_version":
      return "A different version";
    case "same_song":
      return "Same song";
    default:
      return reason.replace(/_/g, " ");
  }
}

export function memberReasons(member: Pick<DuplicateMember, "reasons" | "similarity">): string[] {
  return member.reasons.map((r) => duplicateReasonLabel(r, member.similarity));
}

export function confidenceText(confidence: number): string {
  return `${Math.round(Math.min(1, Math.max(0, confidence)) * 100)}% confident`;
}

export interface QualityFact {
  key: "codec" | "lossless" | "bitrate" | "sample_rate" | "bit_depth";
  label: string;
  /** Best value among the compared members (only when they differ). */
  best?: boolean;
}

const khz = (hz: number) => {
  const k = hz / 1000;
  return `${Number.isInteger(k) ? k : k.toFixed(1).replace(/\.0$/, "")} kHz`;
};

/** Codec, lossless/lossy, bitrate, sample rate and bit depth as short badges. */
export function qualityFacts(format: TrackFormat): QualityFact[] {
  const facts: QualityFact[] = [
    { key: "codec", label: codecName(format.codec) },
    { key: "lossless", label: format.lossless ? "Lossless" : "Lossy" },
  ];
  if (format.bitrate_kbps) facts.push({ key: "bitrate", label: `${Math.round(format.bitrate_kbps)} kbps` });
  if (format.sample_rate_hz) facts.push({ key: "sample_rate", label: khz(format.sample_rate_hz) });
  if (format.bit_depth) facts.push({ key: "bit_depth", label: `${format.bit_depth}-bit` });
  return facts;
}

const NUMERIC: Record<string, (f: TrackFormat) => number> = {
  lossless: (f) => (f.lossless ? 1 : 0),
  bitrate: (f) => f.bitrate_kbps ?? 0,
  sample_rate: (f) => f.sample_rate_hz ?? 0,
  bit_depth: (f) => f.bit_depth ?? 0,
};

/**
 * Quality badges for every member, with `best` set where one member is
 * better than another on that attribute (so the comparison is visible).
 */
export function compareQuality(formats: TrackFormat[]): QualityFact[][] {
  const facts = formats.map(qualityFacts);
  for (const [key, value] of Object.entries(NUMERIC)) {
    const values = formats.map(value);
    const max = Math.max(...values);
    if (values.some((v) => v !== max)) {
      facts.forEach((list, i) => {
        if (values[i] === max && max > 0) for (const fact of list) if (fact.key === key) fact.best = true;
      });
    }
  }
  return facts;
}

/** What resolving several groups did, in one sentence or two. */
export function bulkResultText(result: { resolved: number; skipped: number; merged: number; files_moved_to_trash: number; files_left_in_place: number; backup_problem: string | null }, action: "keep_suggested" | "keep_both"): string {
  const groups = `${result.resolved} group${result.resolved === 1 ? "" : "s"}`;
  const parts = [action === "keep_both" ? `Kept every track of ${groups}.` : `Resolved ${groups}: each kept its suggested copy.`];
  if (action === "keep_suggested" && result.files_moved_to_trash) parts.push(`${result.files_moved_to_trash} file${result.files_moved_to_trash === 1 ? "" : "s"} moved to the backup folder.`);
  if (result.files_left_in_place && !result.backup_problem) parts.push(`${result.files_left_in_place} left in place (read-only library).`);
  if (result.backup_problem) parts.push(`The other files stayed in the library: ${result.backup_problem}`);
  if (result.skipped) parts.push(`${result.skipped} skipped (already resolved, or related versions, which can only be dismissed).`);
  return parts.join(" ");
}

/** Members with the suggested one first. */
export function orderedMembers(group: Pick<DuplicateGroup, "members" | "suggested_keep_track_id">): DuplicateMember[] {
  return [...group.members].sort((a, b) => Number(b.track.id === group.suggested_keep_track_id) - Number(a.track.id === group.suggested_keep_track_id));
}

/** "Kept the copy you chose; 1 other is now part of it. 1 file moved to the backup folder; 1 left in place (read-only library)." */
export function mergeResultText(
  result: { merged: number; files_moved_to_trash: number; files_left_in_place: number; backup_problem?: string | null },
  removeFiles: boolean,
): string {
  const merged = `Kept the copy you chose; ${result.merged === 1 ? "1 other is" : `${result.merged} others are`} now part of it.`;
  if (!removeFiles) return `${merged} Their files stay in the library as extra files of the kept track.`;
  if (result.backup_problem) return `${merged} Their files stayed in the library as extra files of it, because the backup folder can’t be used: ${result.backup_problem}`;
  const moved = `${result.files_moved_to_trash} file${result.files_moved_to_trash === 1 ? "" : "s"} moved to the backup folder`;
  const left = result.files_left_in_place ? `; ${result.files_left_in_place} left in place (read-only library)` : "";
  return `${merged} ${moved}${left}.`;
}
