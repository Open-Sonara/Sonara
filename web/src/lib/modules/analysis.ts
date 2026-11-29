import type { ModuleAnalysisResult } from "@/lib/api/types";

/** Labels of the values audio analysis modules may store (`PUT /tracks/{id}/analysis/module`). */
const LABELS: Record<string, string> = {
  bpm: "Tempo",
  key: "Key",
  energy: "Energy",
  danceability: "Danceability",
  valence: "Mood (valence)",
  acousticness: "Acousticness",
  instrumentalness: "Instrumentalness",
  speechiness: "Speechiness",
  loudness_lufs: "Loudness",
  confidence: "Confidence",
};

const UNIT_FIELDS = new Set(["energy", "danceability", "valence", "acousticness", "instrumentalness", "speechiness", "confidence"]);

export function analysisFieldLabel(field: string): string {
  return LABELS[field] ?? field;
}

export function formatAnalysisValue(field: string, value: string | number | boolean | undefined | null, mode?: string | null): string {
  if (value === undefined || value === null || value === "") return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (field === "bpm" && typeof value === "number") return `${Math.round(value * 10) / 10} BPM`;
  if (field === "key") return mode ? `${value} ${mode}` : String(value);
  if (field === "mode") return String(value);
  if (field === "loudness_lufs" && typeof value === "number") return `${value.toFixed(1)} LUFS`;
  if (UNIT_FIELDS.has(field) && typeof value === "number") return `${Math.round(value * 100)}%`;
  return String(value);
}

/** The values of one module's result as label/value rows (key and mode shown together; labels and extras apart). */
export function moduleAnalysisRows(values: ModuleAnalysisResult["values"]): { field: string; label: string; value: string }[] {
  const rows: { field: string; label: string; value: string }[] = [];
  for (const field of Object.keys(LABELS)) {
    const raw = (values as Record<string, unknown>)[field];
    if (raw === undefined || raw === null) continue;
    rows.push({ field, label: analysisFieldLabel(field), value: formatAnalysisValue(field, raw as string | number, field === "key" ? values.mode : null) });
  }
  if (values.mode && values.key === undefined) rows.push({ field: "mode", label: "Mode", value: values.mode });
  return rows;
}

/** "Sonara measured 120 BPM; this module says 128 BPM. Sonara's value is used." */
export function conflictText(conflict: ModuleAnalysisResult["conflicts"][number]): string {
  const label = analysisFieldLabel(conflict.field).toLowerCase();
  return `${label[0]?.toUpperCase() ?? ""}${label.slice(1)}: Sonara measured ${formatAnalysisValue(conflict.field, conflict.sonara)}, this module says ${formatAnalysisValue(conflict.field, conflict.module)}. Sonara’s value is used.`;
}
