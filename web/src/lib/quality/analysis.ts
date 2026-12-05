/**
 * Sonara Quality (Phase 36), QA: the analysis client (technical analysis, integrity, authenticity, spectrograms,
 * Audio Health, Suspected Transcodes, Corrupted Recordings and the Analysis Queue): types, API calls, query keys,
 * labels and the pure helpers the pages use. Not desktop-synced; no `next/*` imports.
 */
import { api, buildUrl } from "@/lib/api/client";
import { ApiError, apiErrorFromResponse } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { formatDuration } from "@/lib/utils/format";
import { qualityKeys, qualityQuery } from "./api";
import type {
  AudioFileStatus,
  AuthenticityVerdict,
  IntegrityLevel,
  IntegrityStatus,
  Provenance,
  QualityJob,
  QualityJobAccepted,
  QualityJobKind,
} from "./types";

const enc = encodeURIComponent;

// --- vocabularies -------------------------------------------------------------------------------------------------

export const ANALYSIS_STATUSES = ["missing", "ok", "failed", "deferred"] as const;
export type AnalysisStatus = (typeof ANALYSIS_STATUSES)[number];

export const CHECK_RESULTS = ["ok", "warnings", "failed", "unavailable", "skipped"] as const;
export type CheckResult = (typeof CHECK_RESULTS)[number];

export const INTEGRITY_FAILURES = [
  "unreadable_header",
  "no_audio_stream",
  "decode_errors",
  "truncated",
  "duration_mismatch",
  "checksum_mismatch",
  "audio_md5_mismatch",
  "unsupported",
  "empty",
] as const;
export type IntegrityFailure = (typeof INTEGRITY_FAILURES)[number];

export const DIAGNOSTIC_CODES = [
  "clipping",
  "excessive_silence",
  "internal_silence",
  "channel_imbalance",
  "unexpected_mono",
  "phase_cancellation",
  "abrupt_ending",
  "duration_mismatch",
  "unusual_loudness",
  "dc_offset",
  "encoding_artifacts",
] as const;
export type DiagnosticCode = (typeof DIAGNOSTIC_CODES)[number];

export const DIAGNOSTIC_SEVERITIES = ["error", "warning", "advisory"] as const;
export type DiagnosticSeverity = (typeof DIAGNOSTIC_SEVERITIES)[number];

export const SIGNAL_CODES = ["lossy_cutoff", "lossy_provenance", "lossy_encoder_tag", "limited_bandwidth", "reencoded", "upsampled", "padded_bit_depth"] as const;
export type SignalCode = (typeof SIGNAL_CODES)[number];

export const QUEUE_REASONS = ["never", "deferred", "failed", "changed", "stale"] as const;
export type QueueReason = (typeof QUEUE_REASONS)[number];

export type SuspectedKind = "lossy_origin" | "resolution";

/** The job kinds this area starts. */
export const ANALYSIS_JOB_KINDS: readonly QualityJobKind[] = ["analyze", "analyze_scan", "verify", "verify_scan", "spectrogram"];

// --- shapes (server: schemas/quality_analysis.py) ----------------------------------------------------------------

export interface Diagnostic {
  code: DiagnosticCode | string;
  severity: DiagnosticSeverity;
  confidence: number;
  value: number | null;
  message: string;
}

export interface AuthenticitySignal {
  code: SignalCode | string;
  value: unknown;
  weight: number;
  message: string;
}

export interface AuthenticityOverride {
  verdict: AuthenticityVerdict;
  by_id: UUID | null;
  by_name: string | null;
  at: string | null;
  note: string | null;
}

export interface Authenticity {
  /** The verdict that counts: a manager's override, else the analysis's. */
  verdict: AuthenticityVerdict | null;
  analysis_verdict: AuthenticityVerdict | null;
  /** 0–1, the analysis's confidence in its own verdict. */
  confidence: number | null;
  signals: AuthenticitySignal[];
  override: AuthenticityOverride | null;
}

export interface SilenceSummary {
  leading_ms: number;
  trailing_ms: number;
  gaps: { start_ms: number; end_ms: number }[];
  total_ms: number;
  all_silent: boolean;
}

/** `audio_analysis_results.measured` (every key optional: older or failed analyses have fewer). */
export interface AnalysisMeasured {
  samples?: number;
  duration_ms?: number | null;
  sample_rate_hz?: number | null;
  channels?: number | null;
  bit_depth?: number | null;
  effective_bit_depth?: number | null;
  sample_peak_dbfs?: number | null;
  true_peak_dbtp?: number | null;
  integrated_lufs?: number | null;
  loudness_range_lu?: number | null;
  loudness_timeline?: (number | null)[];
  crest_factor_db?: number | null;
  clipped_samples?: number;
  clip_runs?: number;
  channel_correlation?: number | null;
  mono_in_stereo?: boolean;
  silence?: SilenceSummary;
  decode_errors?: number;
  audio_md5_ok?: boolean;
}

export type SpectrumShape = "full_band" | "sharp" | "gradual";

/** The spectrogram in words (so it's never colour-only). */
export interface SpectralSummary {
  text: string;
  shape: SpectrumShape | null;
  cutoff_hz: number | null;
  drop_db?: number | null;
  nyquist_hz?: number;
  start_ms?: number | null;
  end_ms?: number | null;
}

export interface AnalysisSpectral {
  nyquist_hz?: number;
  cutoff_hz?: number | null;
  cutoff_confidence?: number | null;
  bands?: number[];
  band_hz?: number;
  energy_above?: Record<string, number>;
  summary?: SpectralSummary;
}

export interface AnalysisClaims {
  codec?: string | null;
  codec_profile?: string | null;
  container?: string | null;
  bitrate_kbps?: number | null;
  bitrate_mode?: string | null;
  encoder?: string | null;
  lossless?: boolean | null;
  extension_mismatch?: string | null;
  unsupported?: boolean;
  [key: string]: unknown;
}

/** `GET /audio-files/{id}/analysis`. */
export interface Analysis {
  audio_file_id: UUID;
  track_id: UUID | null;
  current_algorithm_version: number;
  status: AnalysisStatus;
  /** False when the result is of another algorithm version or an older version of the file. */
  current: boolean;
  error: string | null;
  algorithm_version: number | null;
  analyzed_at: string | null;
  elapsed_ms: number | null;
  measured: AnalysisMeasured;
  spectral: AnalysisSpectral;
  claims: AnalysisClaims;
  diagnostics: Diagnostic[];
  authenticity: Authenticity | null;
}

export interface IntegrityCheck {
  id: UUID;
  level: IntegrityLevel;
  result: CheckResult;
  failure: IntegrityFailure | null;
  trigger: string;
  detail: string | null;
  decoder_messages: number | null;
  measured_duration_ms: number | null;
  header_duration_ms: number | null;
  content_version: string | null;
  storage_check_id: UUID | null;
  job_id: UUID | null;
  checked_at: string;
}

/** `GET /audio-files/{id}/integrity`. */
export interface IntegrityView {
  audio_file_id: UUID;
  track_id: UUID | null;
  status: IntegrityStatus;
  level: IntegrityLevel | null;
  checked_at: string | null;
  checks: IntegrityCheck[];
}

export interface IntegritySummary {
  status: IntegrityStatus;
  level: IntegrityLevel | null;
  checked_at: string | null;
  latest: IntegrityCheck | null;
}

/** One fact with where it came from (`Fact.to_json`: `source` and `confidence` only when known). */
export interface TechnicalFact<T> {
  value: T | null;
  provenance: Provenance;
  source?: string | null;
  confidence?: number | null;
}

export interface TechnicalFacts {
  codec: TechnicalFact<string>;
  codec_profile: TechnicalFact<string>;
  container: TechnicalFact<string>;
  bitrate_kbps: TechnicalFact<number>;
  bitrate_mode: TechnicalFact<string>;
  sample_rate_hz: TechnicalFact<number>;
  bit_depth: TechnicalFact<number>;
  effective_bit_depth: TechnicalFact<number>;
  channels: TechnicalFact<number>;
  channel_layout: TechnicalFact<string>;
  duration_ms: TechnicalFact<number>;
  size_bytes: TechnicalFact<number>;
  encoder: TechnicalFact<string>;
  lossless: TechnicalFact<boolean>;
  lossless_basis: string | null;
  provenance_source: string | null;
  [key: string]: unknown;
}

export interface TechnicalFile {
  audio_file_id: UUID;
  primary: boolean;
  status: AudioFileStatus;
  codec: string;
  container: string;
  facts: TechnicalFacts;
  analysis: Analysis;
  integrity: IntegritySummary;
}

/** `GET /tracks/{id}/quality/technical`. */
export interface Technical {
  track_id: UUID;
  title: string;
  /** False when FFmpeg isn't installed: nothing that decodes can start. */
  ffmpeg: boolean;
  can_manage: boolean;
  files: TechnicalFile[];
}

/** A file in a Quality list, with its recording. */
export interface QualityFile {
  audio_file_id: UUID;
  track_id: UUID | null;
  title: string | null;
  artist: string | null;
  codec: string;
  container: string;
  sample_rate_hz: number | null;
  bit_depth: number | null;
  bitrate_kbps: number | null;
  primary: boolean;
  file_status: AudioFileStatus;
}

export interface QueueItem extends QualityFile {
  reason: QueueReason;
  integrity_status: IntegrityStatus;
  error: string | null;
  created_at: string;
}

export interface QueuePage {
  items: QueueItem[];
  next_cursor: string | null;
  counts: { awaiting_analysis: number; awaiting_verification: number };
  active_jobs: QualityJob[];
}

export interface SuspectedItem extends QualityFile {
  authenticity: Authenticity | null;
  analyzed_at: string | null;
  effective_bit_depth: number | null;
  cutoff_hz: number | null;
  current: boolean;
}

export interface SuspectedPage {
  items: SuspectedItem[];
  next_cursor: string | null;
}

export interface FailureItem extends QualityFile {
  integrity_status: IntegrityStatus;
  integrity_level: IntegrityLevel | null;
  checked_at: string | null;
  check: IntegrityCheck | null;
}

export interface FailurePage {
  items: FailureItem[];
  next_cursor: string | null;
}

export type RecentCheck = QualityFile & IntegrityCheck;

export interface SkippedFormat {
  library_root_id: UUID;
  library_name: string;
  extension: string;
  count: number;
}

/** `GET /quality/health` (Audio Health). */
export interface Health {
  files: number;
  present: number;
  missing: number;
  unreadable: number;
  integrity: Partial<Record<IntegrityStatus, number>>;
  analysis: Partial<Record<"current" | "stale" | "failed" | "deferred" | "never", number>>;
  authenticity: Partial<Record<AuthenticityVerdict | "inflated_resolution", number>>;
  diagnostic_errors: number;
  recent_failures: RecentCheck[];
  recent_unavailable: RecentCheck[];
  skipped_formats: SkippedFormat[];
  scans: {
    analysis_enabled: boolean;
    verification_enabled: boolean;
    window_start: string | null;
    window_end: string | null;
    timezone: string;
    library_scan_level: IntegrityLevel;
    acquisition_level: IntegrityLevel;
  };
  ffmpeg: boolean;
  active_jobs: number;
  algorithm_version: number;
}

export interface ListParams {
  limit?: number;
  cursor?: string | null;
}

/** A spectrogram's segment: both null for the whole file. */
export interface SpectrogramView {
  start_ms: number | null;
  end_ms: number | null;
}

export interface SpectrogramSize {
  width: number;
  height: number;
}

export type SpectrogramResult = { kind: "image"; blob: Blob } | { kind: "job"; job: QualityJob };

// --- API ----------------------------------------------------------------------------------------------------------

/** Fetch a spectrogram: the PNG when it's rendered, else the job rendering it (202). Throws an {@link ApiError}. */
export async function fetchSpectrogram(audioFileId: UUID, view: SpectrogramView, size: SpectrogramSize, signal?: AbortSignal): Promise<SpectrogramResult> {
  const url = buildUrl(`/audio-files/${enc(audioFileId)}/spectrogram`, { start_ms: view.start_ms, end_ms: view.end_ms, width: size.width, height: size.height });
  let response: Response;
  try {
    response = await fetch(url, { credentials: "same-origin", headers: { Accept: "image/png, application/json" }, signal });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError({ status: 0, code: "network_error", message: "Could not reach the Sonara server. Check your connection and try again." });
  }
  if (response.status === 200) return { kind: "image", blob: await response.blob() };
  const text = await response.text();
  let body: unknown = text;
  try {
    body = text ? JSON.parse(text) : undefined;
  } catch {
    // not JSON: keep the text for the error
  }
  if (response.status === 202) return { kind: "job", job: (body as QualityJobAccepted).job };
  throw apiErrorFromResponse(response.status, body, response.headers);
}

export const analysisApi = {
  technical: (trackId: UUID) => api.get<Technical>(`/tracks/${enc(trackId)}/quality/technical`),
  analysis: (audioFileId: UUID) => api.get<Analysis>(`/audio-files/${enc(audioFileId)}/analysis`),
  integrity: (audioFileId: UUID, limit?: number) => api.get<IntegrityView>(`/audio-files/${enc(audioFileId)}/integrity${qualityQuery({ limit })}`),
  /** Analyze a recording's files (none given: every present file). */
  analyze: (trackId: UUID, audioFileIds: UUID[] = []) => api.post<QualityJobAccepted>(`/tracks/${enc(trackId)}/quality/analyze`, { audio_file_ids: audioFileIds }),
  /** Verify a recording's files at a level (none given: every present file). */
  verify: (trackId: UUID, level: IntegrityLevel, audioFileIds: UUID[] = []) =>
    api.post<QualityJobAccepted>(`/tracks/${enc(trackId)}/quality/verify`, { level, audio_file_ids: audioFileIds }),
  /** Verify many recordings, or the whole library (quality.manage). */
  verifyLibrary: (level: IntegrityLevel, trackIds: UUID[] = []) => api.post<QualityJobAccepted>("/quality/verify", { level, track_ids: trackIds }),
  /** Record (or clear, with null) a manager's verdict as evidence. */
  setAuthenticity: (audioFileId: UUID, verdict: AuthenticityVerdict | null, note: string | null) =>
    api.put<Analysis>(`/audio-files/${enc(audioFileId)}/authenticity`, { verdict, note }),
  health: () => api.get<Health>("/quality/health"),
  queue: (params: ListParams = {}) => api.get<QueuePage>(`/quality/analysis/queue${qualityQuery(params)}`),
  suspected: (params: ListParams & { kind?: SuspectedKind } = {}) => api.get<SuspectedPage>(`/quality/suspected-transcodes${qualityQuery(params)}`),
  failures: (params: ListParams = {}) => api.get<FailurePage>(`/quality/integrity-failures${qualityQuery(params)}`),
  spectrogram: fetchSpectrogram,
};

/**
 * Query keys. Track data lives under `qualityKeys.track(id)` so the real-time handler refreshes it when a job for the
 * recording finishes; the lists live under `["quality", "analysis"]`. Spectrograms stay outside the track key on
 * purpose: refreshing one can start a rendering job, which only a person's action should do.
 */
export const analysisKeys = {
  all: ["quality", "analysis"] as const,
  technical: (trackId: UUID) => [...qualityKeys.track(trackId), "analysis"] as const,
  spectrogram: (audioFileId: UUID, view: SpectrogramView, size: SpectrogramSize) =>
    ["quality", "analysis", "spectrogram", audioFileId, view.start_ms, view.end_ms, size.width, size.height] as const,
  health: ["quality", "analysis", "health"] as const,
  queue: ["quality", "analysis", "queue"] as const,
  suspected: (kind: SuspectedKind) => ["quality", "analysis", "suspected", kind] as const,
  failures: ["quality", "analysis", "failures"] as const,
};

// --- labels -------------------------------------------------------------------------------------------------------

/** The spec's classifications (§52.6), worded so a verdict reads as an estimate. */
export const AUTHENTICITY_LABELS: Record<AuthenticityVerdict, string> = {
  no_indicators: "No suspicious indicators",
  possible_lossy_origin: "Possibly transcoded",
  likely_lossy_origin: "Strong transcoding indicators",
  confirmed_by_source: "Confirmed genuine by source evidence",
  not_assessable: "Inconclusive",
};

export const INTEGRITY_STATUS_LABELS: Record<IntegrityStatus, string> = {
  unknown: "Not verified",
  ok: "Intact",
  warnings: "Warnings",
  failed: "Damaged",
  unavailable: "Couldn’t be read",
};

export const INTEGRITY_STATUS_HELP: Record<IntegrityStatus, string> = {
  unknown: "This file hasn’t been verified yet.",
  ok: "The last check found nothing wrong.",
  warnings: "The last check found something worth a look, such as a few decoder errors or a length that doesn’t match its header.",
  failed: "The last check found damage. Sonara doesn’t repair or delete it: replace it from a backup or a better source.",
  unavailable: "Its storage didn’t answer when Sonara tried to read it. That isn’t damage; it’s checked again later.",
};

export const CHECK_RESULT_LABELS: Record<CheckResult, string> = {
  ok: "OK",
  warnings: "Warnings",
  failed: "Failed",
  unavailable: "Couldn’t read",
  skipped: "Skipped",
};

export const LEVEL_LABELS: Record<IntegrityLevel, string> = {
  metadata: "Headers",
  container: "Container",
  partial_decode: "Partial decode",
  full_decode: "Full decode",
  checksum: "Checksum",
  comprehensive: "Comprehensive",
};

export const LEVEL_HELP: Record<IntegrityLevel, string> = {
  metadata: "Reads the tags and headers.",
  container: "Checks the file has an audio stream FFmpeg can decode and that its format matches its extension.",
  partial_decode: "Decodes the first and last 15 seconds, which finds most truncated files.",
  full_decode: "Decodes every sample, counts decoder errors and checks a FLAC file’s stored checksum.",
  checksum: "Compares the bytes with the checksum Sonara recorded (the first check records it).",
  comprehensive: "A full decode, an analysis and the checksum, from one read of the file.",
};

/** The levels that need FFmpeg on the server. */
export const DECODE_LEVELS: readonly IntegrityLevel[] = ["container", "partial_decode", "full_decode", "comprehensive"];

export const FAILURE_LABELS: Record<IntegrityFailure, string> = {
  unreadable_header: "Unreadable header",
  no_audio_stream: "No audio stream",
  decode_errors: "Decoder errors",
  truncated: "Truncated",
  duration_mismatch: "Length doesn’t match",
  checksum_mismatch: "Checksum doesn’t match",
  audio_md5_mismatch: "Audio checksum (MD5) doesn’t match",
  unsupported: "Unsupported format",
  empty: "Empty",
};

export const DIAGNOSTIC_LABELS: Record<DiagnosticCode, string> = {
  clipping: "Clipping",
  excessive_silence: "Long silence",
  internal_silence: "Silence within the recording",
  channel_imbalance: "Channel imbalance",
  unexpected_mono: "Mono in a stereo file",
  phase_cancellation: "Phase cancellation",
  abrupt_ending: "Abrupt ending",
  duration_mismatch: "Length differs",
  unusual_loudness: "Unusual loudness",
  dc_offset: "DC offset",
  encoding_artifacts: "Encoding artifacts",
};

export const SEVERITY_LABELS: Record<DiagnosticSeverity, string> = {
  error: "Technical error",
  warning: "Warning",
  advisory: "Observation",
};

export const SIGNAL_LABELS: Record<SignalCode, string> = {
  lossy_cutoff: "Lossy-style cutoff",
  lossy_provenance: "From a lossy-only source",
  lossy_encoder_tag: "Lossy encoder in the tags",
  limited_bandwidth: "Limited bandwidth",
  reencoded: "Possibly re-encoded",
  upsampled: "Upsampled",
  padded_bit_depth: "Padded bit depth",
};

export const QUEUE_REASON_LABELS: Record<QueueReason, string> = {
  never: "Never analyzed",
  deferred: "Couldn’t be read last time",
  failed: "Analysis failed",
  changed: "File changed",
  stale: "Older analysis",
};

export const PROVENANCE_LABELS: Record<Provenance, string> = {
  measured: "Measured",
  claimed: "Claimed",
  estimated: "Estimated",
  unknown: "Unknown",
};

export const JOB_KIND_LABELS: Partial<Record<QualityJobKind, string>> = {
  analyze: "Analysis",
  analyze_scan: "Analysis of several files",
  verify: "Verification",
  verify_scan: "Verification of several files",
  spectrogram: "Spectrogram",
};

/** A label for a value from the server, falling back to the value itself (a newer server may send more). */
export function labelOf<K extends string>(labels: Partial<Record<K, string>>, value: string | null | undefined, fallback = "—"): string {
  if (!value) return fallback;
  return labels[value as K] ?? value.replaceAll("_", " ");
}

/**
 * What a verdict means, with its uncertainty spelled out (§52.6: a spectral cutoff alone never proves a lossy
 * origin). `confidence` is the analysis's own, 0–1.
 */
export function authenticityExplanation(authenticity: Pick<Authenticity, "verdict" | "confidence" | "override"> | null | undefined): string {
  if (!authenticity || !authenticity.verdict) return "Not analyzed yet.";
  const pct = authenticity.confidence != null ? ` (confidence ${formatConfidence(authenticity.confidence)})` : "";
  const estimate = "This is an estimate: mastering filters and older recordings can look the same, and nothing is changed or replaced because of it.";
  if (authenticity.override && authenticity.override.verdict === authenticity.verdict) {
    const by = authenticity.override.by_name ? ` by ${authenticity.override.by_name}` : "";
    return `Set by a person${by}, recorded as evidence. Sonara’s own analysis is kept beside it.`;
  }
  switch (authenticity.verdict) {
    case "likely_lossy_origin":
      return `Several signals point to a lossy source${pct}. ${estimate}`;
    case "possible_lossy_origin":
      return `Some signals point to a lossy source${pct}, not enough to be sure. ${estimate}`;
    case "no_indicators":
      return "No signs of a lossy source were found. That makes a lossy origin unlikely, but doesn’t prove the file is genuine.";
    case "confirmed_by_source":
      return "Reliable source evidence confirms this file. Only a person can confirm this; Sonara’s analysis never does.";
    case "not_assessable":
      return "There wasn’t enough to judge: too little audio, a lossy format where the question doesn’t apply, or the file couldn’t be decoded.";
    default:
      return "";
  }
}

// --- formatting ---------------------------------------------------------------------------------------------------

export function formatConfidence(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return `${Math.round(Math.max(0, Math.min(1, value)) * 100)}%`;
}

/** 44100 → "44.1 kHz", 48000 → "48 kHz". */
export function formatSampleRate(hz: number | null | undefined): string {
  if (hz == null || !Number.isFinite(hz) || hz <= 0) return "—";
  const khz = hz / 1000;
  return `${Number.isInteger(khz) ? khz : khz.toFixed(1)} kHz`;
}

/** A frequency: 16000 → "16.0 kHz", 800 → "800 Hz". */
export function formatHz(hz: number | null | undefined): string {
  if (hz == null || !Number.isFinite(hz)) return "—";
  return hz >= 1000 ? `${(hz / 1000).toFixed(1)} kHz` : `${Math.round(hz)} Hz`;
}

export function formatBitrate(kbps: number | null | undefined, mode?: string | null): string {
  if (kbps == null || !Number.isFinite(kbps) || kbps <= 0) return "—";
  const m = mode && mode !== "unknown" ? ` ${mode.toUpperCase()}` : "";
  return `${Math.round(kbps).toLocaleString("en-US")} kbps${m}`;
}

export function formatChannels(channels: number | null | undefined, layout?: string | null): string {
  if (channels == null || channels <= 0) return "—";
  const base = channels === 1 ? "Mono" : channels === 2 ? "Stereo" : `${channels} channels`;
  return layout && channels > 2 ? `${base} (${layout})` : base;
}

/** A level with its unit, one decimal: −14.2 LUFS. Uses a real minus sign. */
export function formatLevel(value: number | null | undefined, unit: string): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const text = Math.abs(value).toFixed(1);
  return `${value < 0 && text !== "0.0" ? "−" : ""}${text} ${unit}`;
}

/** Milliseconds as m:ss (h:mm:ss for long files). */
export function formatMs(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return "—";
  return formatDuration(ms / 1000);
}

/** Bit depth with the bits actually used when fewer ("24-bit (16 used)"). */
export function formatBitDepth(bitDepth: number | null | undefined, effective?: number | null): string {
  if (bitDepth == null || bitDepth <= 0) return effective ? `${effective}-bit used` : "—";
  if (effective && effective < bitDepth) return `${bitDepth}-bit (${effective} used)`;
  return `${bitDepth}-bit`;
}

/** A compact format line for lists: "FLAC · 44.1 kHz · 16-bit" or "MP3 · 320 kbps". */
export function formatLine(file: Pick<QualityFile, "codec" | "sample_rate_hz" | "bit_depth" | "bitrate_kbps">): string {
  const parts = [file.codec ? file.codec.toUpperCase() : "Unknown format"];
  if (file.sample_rate_hz) parts.push(formatSampleRate(file.sample_rate_hz));
  if (file.bit_depth) parts.push(`${file.bit_depth}-bit`);
  else if (file.bitrate_kbps) parts.push(formatBitrate(file.bitrate_kbps));
  return parts.join(" · ");
}

/** A short state line for an analysis job (the track part shows it while one runs). */
export function jobStatusText(job: Pick<QualityJob, "kind" | "state" | "progress" | "waiting_for" | "error">): string {
  const what = job.kind.startsWith("verify") ? "Verifying" : job.kind === "spectrogram" ? "Drawing the spectrogram" : "Analyzing";
  const pct = job.progress != null ? ` ${Math.round(job.progress * 100)}%` : "";
  switch (job.state) {
    case "queued":
      return `${what}: queued`;
    case "running":
    case "pausing":
      return `${what}…${pct}`;
    case "paused":
      return `${what}: paused`;
    case "waiting":
      return job.waiting_for === "window" || job.waiting_for === "budget"
        ? `${what}: waiting for the storage’s transfer window or budget`
        : `${what}: waiting, the file’s storage isn’t reachable right now`;
    case "failed":
      return job.error ? `${what} failed: ${job.error}` : `${what} failed`;
    case "cancelled":
      return `${what}: cancelled`;
    default:
      return `${what}: done`;
  }
}

// --- spectrogram zoom ---------------------------------------------------------------------------------------------

export const SPECTROGRAM_MIN_SEGMENT_MS = 1000;
export const WHOLE_FILE: SpectrogramView = { start_ms: null, end_ms: null };

export function isWholeFile(view: SpectrogramView): boolean {
  return view.start_ms == null && view.end_ms == null;
}

function range(view: SpectrogramView, durationMs: number): [number, number] {
  return isWholeFile(view) ? [0, durationMs] : [view.start_ms ?? 0, view.end_ms ?? durationMs];
}

function fit(start: number, width: number, durationMs: number): SpectrogramView {
  if (width >= durationMs) return WHOLE_FILE;
  const s = Math.round(Math.max(0, Math.min(start, durationMs - width)));
  return { start_ms: s, end_ms: Math.round(s + width) };
}

/** Whether the view can zoom in further (segments are at least a second). */
export function canZoomIn(view: SpectrogramView, durationMs: number | null | undefined): boolean {
  if (!durationMs || durationMs < SPECTROGRAM_MIN_SEGMENT_MS * 2) return false;
  const [s, e] = range(view, durationMs);
  return e - s > SPECTROGRAM_MIN_SEGMENT_MS;
}

/** Half the width, around the middle of the current view. */
export function zoomIn(view: SpectrogramView, durationMs: number): SpectrogramView {
  const [s, e] = range(view, durationMs);
  const width = Math.max(SPECTROGRAM_MIN_SEGMENT_MS, (e - s) / 2);
  return fit((s + e) / 2 - width / 2, width, durationMs);
}

/** Twice the width (the whole file once it covers it). */
export function zoomOut(view: SpectrogramView, durationMs: number): SpectrogramView {
  const [s, e] = range(view, durationMs);
  const width = (e - s) * 2;
  return fit((s + e) / 2 - width / 2, width, durationMs);
}

/** Move by half the view's width, earlier (-1) or later (1), staying inside the file. */
export function pan(view: SpectrogramView, durationMs: number, direction: -1 | 1): SpectrogramView {
  if (isWholeFile(view)) return view;
  const [s, e] = range(view, durationMs);
  const width = e - s;
  return fit(s + (direction * width) / 2, width, durationMs);
}

export function canPan(view: SpectrogramView, durationMs: number | null | undefined, direction: -1 | 1): boolean {
  if (isWholeFile(view) || !durationMs) return false;
  const [s, e] = range(view, durationMs);
  return direction < 0 ? s > 0 : e < durationMs;
}

/** "0:00–3:45" for the view. */
export function viewLabel(view: SpectrogramView, durationMs: number | null | undefined): string {
  if (isWholeFile(view)) return durationMs ? `Whole file, 0:00–${formatMs(durationMs)}` : "Whole file";
  return `${formatMs(view.start_ms)}–${formatMs(view.end_ms)}`;
}
