import type { AcquisitionSettings, AudioSettings, BackgroundSettings, LibrarySettings, MatchingSettings } from "@/lib/api/types";
import { AUDIO_FORMATS } from "@/lib/api/types";
import { validateOrganizationTemplate } from "./template";
import {
  type FieldErrors,
  validateIntegerRange,
  validateStorageLimit,
  validateTranscodingBitrates,
} from "./validation";

/** Field keys match the API's `details.fields` paths so server errors land on the same inputs. */

export function validateAudioSettings(value: AudioSettings): FieldErrors {
  const errors: FieldErrors = {};
  if (value.preferred_formats.length === 0) {
    errors.preferred_formats = "Keep at least one preferred format.";
  } else if (value.preferred_formats.some((f) => !(AUDIO_FORMATS as readonly string[]).includes(f))) {
    errors.preferred_formats = "Remove unsupported formats.";
  } else if (new Set(value.preferred_formats).size !== value.preferred_formats.length) {
    errors.preferred_formats = "Each format can appear only once.";
  }
  Object.assign(errors, validateTranscodingBitrates(value.transcoding));
  const cache = value.transcoding.cache_limit_gb;
  if (cache !== undefined && (!Number.isInteger(cache) || cache < 1 || cache > 10000)) errors["transcoding.cache_limit_gb"] = "Use 1–10,000 GB.";
  const storage = validateStorageLimit(value.storage_limit_gb);
  if (storage) errors.storage_limit_gb = storage;
  return errors;
}

export function validateLibrarySettings(value: LibrarySettings): FieldErrors {
  const errors: FieldErrors = {};
  const template = validateOrganizationTemplate(value.organization_template);
  if (template) errors.organization_template = template;
  const badPattern = value.excluded_patterns.find((p) => p.trim().length === 0 || p.length > 512);
  if (badPattern !== undefined) errors.excluded_patterns = "Patterns must be non-empty and at most 512 characters.";
  if (value.enrichment.enabled && value.enrichment.providers.length === 0) {
    errors["enrichment.providers"] = "Choose at least one source, or turn enrichment off.";
  }
  // Phase 33: the folders of version types are checked like the organization template.
  const badVersion = Object.entries(value.version_templates ?? {}).find(([, t]) => t.trim() && validateOrganizationTemplate(t));
  if (badVersion) errors.version_templates = `${badVersion[0]}: ${validateOrganizationTemplate(badVersion[1])}`;
  return errors;
}

/** `maxDownloadConcurrency` comes from GET /settings/limits (the deployment ceiling). */
export function validateBackgroundSettings(value: BackgroundSettings, maxDownloadConcurrency = 64): FieldErrors {
  const errors: FieldErrors = {};
  const interval = validateIntegerRange(value.scan_interval_minutes, 15, 10080, "number of minutes");
  if (interval) errors.scan_interval_minutes = interval;
  const concurrency = validateIntegerRange(value.download_concurrency, 1, Math.max(1, maxDownloadConcurrency), "number");
  if (concurrency) errors.download_concurrency = concurrency;
  const refresh = validateIntegerRange(value.metadata_refresh_days, 1, 3650, "number of days");
  if (refresh) errors.metadata_refresh_days = refresh;
  const hour = validateIntegerRange(value.maintenance_hour, 0, 23, "hour");
  if (hour) errors.maintenance_hour = hour;
  return errors;
}

/** "every 6 hours", "every 90 minutes", "every 7 days". */
export function describeInterval(minutes: number): string {
  if (!Number.isFinite(minutes) || minutes <= 0) return "";
  if (minutes % 1440 === 0) {
    const days = minutes / 1440;
    return days === 1 ? "every day" : `every ${days} days`;
  }
  if (minutes % 60 === 0) {
    const hours = minutes / 60;
    return hours === 1 ? "every hour" : `every ${hours} hours`;
  }
  return `every ${minutes} minutes`;
}

/** Splits a textarea into trimmed, non-empty lines. */
export function linesToList(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function validateMatchingSettings(value: MatchingSettings): FieldErrors {
  const errors: FieldErrors = {};
  const auto = validateIntegerRange(value.auto_threshold, 0, 100, "score");
  if (auto) errors.auto_threshold = auto;
  const review = validateIntegerRange(value.review_threshold, 0, 100, "score");
  if (review) errors.review_threshold = review;
  if (!auto && !review && value.review_threshold > value.auto_threshold) {
    errors.review_threshold = "The review threshold can’t be higher than the automatic one.";
  }
  return errors;
}

export function validateAcquisitionSettings(value: AcquisitionSettings): FieldErrors {
  const errors: FieldErrors = {};
  const size = validateIntegerRange(value.max_file_size_mb, 1, 100_000, "size in MB");
  if (size) errors.max_file_size_mb = size;
  const min = validateIntegerRange(value.min_duration_s, 0, 86_400, "number of seconds");
  if (min) errors.min_duration_s = min;
  const max = validateIntegerRange(value.max_duration_s, 1, 86_400, "number of seconds");
  if (max) errors.max_duration_s = max;
  if (!min && !max && value.max_duration_s < value.min_duration_s) {
    errors.max_duration_s = "The maximum must be at least the minimum duration.";
  }
  if (!Number.isFinite(value.min_free_space_gb) || value.min_free_space_gb < 0) {
    errors.min_free_space_gb = "Enter zero or a positive number of gigabytes.";
  }
  return errors;
}
