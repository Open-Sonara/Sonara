import type { DuplicateSettings, RecognitionSettings } from "@/lib/api/types";
import type { FieldErrors } from "@/lib/utils/validation";

/** 0.97 → 97 (whole percent, for the settings inputs). */
export function fractionToPercent(value: number): number {
  return Number.isFinite(value) ? Math.round(value * 100) : Number.NaN;
}

/** 97 → 0.97; NaN stays NaN so validation can report an empty field. */
export function percentToFraction(value: number): number {
  return Number.isFinite(value) ? Math.round(value) / 100 : Number.NaN;
}

const inRange = (v: number, min: number, max: number) => Number.isFinite(v) && v >= min && v <= max;

export function validateRecognitionSettings(value: RecognitionSettings): FieldErrors {
  return inRange(value.auto_apply_score, 0.5, 1) ? {} : { auto_apply_score: "Use 50–100%." };
}

export function validateDuplicateSettings(value: DuplicateSettings): FieldErrors {
  return inRange(value.min_confidence, 0.9, 1) ? {} : { min_confidence: "Use 90–100%." };
}
