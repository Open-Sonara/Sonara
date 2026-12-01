import type { StreamingQuality, TranscodeCodec } from "@/lib/api/types";

/** The bitrates the server streams custom quality at (other values snap to the nearest). */
export const CUSTOM_BITRATES = [64, 96, 128, 160, 192, 256, 320] as const;

export function snapBitrate(kbps: number | null | undefined): number {
  const value = kbps ?? 192;
  return CUSTOM_BITRATES.reduce((best, b) => (Math.abs(b - value) < Math.abs(best - value) ? b : best), 192);
}

/** A quality being edited: `quality` null means "same as the other one" (remote connections only). */
export interface QualityDraft {
  quality: StreamingQuality | null;
  bitrate: number;
  codec: TranscodeCodec | null;
}

export const QUALITY_CHOICES: { value: StreamingQuality; label: string; description: string }[] = [
  { value: "original", label: "Original", description: "Stream the file as stored when your browser can play it; otherwise the server transcodes." },
  {
    value: "lossless",
    label: "Lossless only",
    description: "Lossless files stay lossless (sent as FLAC when your browser can’t play their format). Lossy files play as they are: they’re never converted to FLAC.",
  },
  { value: "high", label: "High", description: "Transcoded at the server’s high bitrate." },
  { value: "standard", label: "Standard", description: "Transcoded at the server’s standard bitrate. A good balance on mobile networks." },
  { value: "data_saver", label: "Data saver", description: "Transcoded at the server’s lowest bitrate." },
  { value: "custom", label: "Custom", description: "Choose your own bitrate, from 64 to 320 kbps, and codec." },
];

export const QUALITY_LABELS: Record<StreamingQuality, string> = {
  original: "Original",
  lossless: "Lossless only",
  high: "High",
  standard: "Standard",
  data_saver: "Data saver",
  custom: "Custom",
};
