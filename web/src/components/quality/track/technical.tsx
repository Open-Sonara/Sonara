/**
 * Sonara Quality (Phase 36), QA: the recording's technical quality (actual codec, sample rate, bit depth, bitrate with provenance), integrity, authenticity with its uncertainty spelled out, loudness and the spectrogram with zoom and a text summary; actions Analyze and Verify integrity. Owned by QA; set `available` to true once it works.
 */
import type { QualityPart } from "./types";

function TechnicalPart(): null {
  return null;
}

export const Technical: QualityPart = { available: false, heading: "Technical quality", Component: TechnicalPart };
