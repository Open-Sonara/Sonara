import type { DuplicateGroup, DuplicateMember, TrackFormat } from "@/lib/api/types";
import { codecName } from "./track-mapping";

export const DUPLICATE_KIND_LABELS: Record<string, string> = {
  identical: "Identical files",
  same_recording: "Same recording",
  possible: "Possibly the same, not confirmed by sound",
};

export function duplicateKindLabel(kind: string): string {
  return DUPLICATE_KIND_LABELS[kind] ?? kind.replace(/_/g, " ");
}

/** A reason a member was grouped, in plain words. */
export function duplicateReasonLabel(reason: string, similarity: number | null | undefined): string {
  switch (reason) {
    case "isrc":
      return "Same ISRC";
    case "musicbrainz":
      return "Same MusicBrainz recording";
    case "fingerprint":
      return typeof similarity === "number" ? `Sounds identical (${Math.round(similarity * 100)}% similar)` : "Sounds identical";
    case "metadata":
      return "Same title, artist and length";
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

/** Members with the suggested one first. */
export function orderedMembers(group: Pick<DuplicateGroup, "members" | "suggested_keep_track_id">): DuplicateMember[] {
  return [...group.members].sort((a, b) => Number(b.track.id === group.suggested_keep_track_id) - Number(a.track.id === group.suggested_keep_track_id));
}

/** "Merged 1 track. 2 files moved to the trash; 1 left in place (read-only library)." */
export function mergeResultText(result: { merged: number; files_moved_to_trash: number; files_left_in_place: number }, removeFiles: boolean): string {
  const merged = `Merged ${result.merged} track${result.merged === 1 ? "" : "s"} into the one you kept.`;
  if (!removeFiles) return `${merged} Their files stay in the library as extra files of the kept track.`;
  const moved = `${result.files_moved_to_trash} file${result.files_moved_to_trash === 1 ? "" : "s"} moved to Sonara’s trash folder`;
  const left = result.files_left_in_place ? `; ${result.files_left_in_place} left in place (read-only library)` : "";
  return `${merged} ${moved}${left}.`;
}
