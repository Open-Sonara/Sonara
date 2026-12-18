/** Made-up data for W4's tests: a dataset with a field of every kind. Only tests import it. */
import type { DatasetInfo, FieldInfo, FilterOp } from "../types";

const CHOICE: FilterOp[] = ["eq", "ne", "in", "not_in", "empty", "not_empty"];
const NUMBER: FilterOp[] = ["eq", "ne", "gt", "gte", "lt", "lte", "between", "empty", "not_empty"];
const TIME: FilterOp[] = ["eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "between"];

export function field(key: string, label: string, over: Partial<FieldInfo> = {}): FieldInfo {
  return { key, label, kind: "choice", entity: null, grain: null, ops: CHOICE, unit: null, minimum: null, maximum: null, group: "", values: [], ...over };
}

export const SONGS: DatasetInfo = {
  key: "songs",
  label: "Songs",
  description: "The songs of the tests.",
  scope: "library",
  listening: false,
  timeless: false,
  has_items: true,
  metrics: [
    { key: "tracks", label: "Tracks", unit: "count", additive: true, basis: "measured", definition: null, description: "" },
    { key: "duration_ms", label: "Length", unit: "ms", additive: true, basis: "measured", definition: null, description: "" },
    { key: "score", label: "Score", unit: "percent", additive: false, basis: "measured", definition: null, description: "" },
  ],
  dimensions: [
    { key: "artist", label: "Artist", kind: "entity", entity: "artist", grain: null, overlaps: true, basis: "measured", description: "", values: [] },
    { key: "codec", label: "Codec", kind: "choice", entity: null, grain: null, overlaps: false, basis: "measured", description: "", values: [] },
    { key: "day", label: "Day", kind: "time", entity: null, grain: "day", overlaps: false, basis: "measured", description: "", values: [] },
    { key: "month", label: "Month", kind: "time", entity: null, grain: "month", overlaps: false, basis: "measured", description: "", values: [] },
  ],
  fields: [
    field("artist", "Artist", { kind: "entity", entity: "artist" }),
    field("codec", "Codec"),
    field("decade", "Decade", { values: [{ id: "1990", label: "1990s" }, { id: "2000", label: "2000s" }] }),
    field("year", "Release year", { kind: "number", ops: NUMBER, minimum: 0, maximum: 3000 }),
    field("duration", "Length", { kind: "number", ops: NUMBER, unit: "ms", minimum: 0 }),
    field("size", "Size", { kind: "number", ops: NUMBER, unit: "bytes", minimum: 0 }),
    field("title", "Title", { kind: "text", ops: ["eq", "ne", "contains", "not_contains", "empty", "not_empty"] }),
    field("explicit", "Explicit", { kind: "bool", ops: ["eq"] }),
    field("currency", "Currency", { ops: ["eq"] }),
    field("day", "Day", { kind: "time", grain: "day", ops: TIME }),
    field("week", "Week", { kind: "time", grain: "week", ops: TIME }),
    field("month", "Month", { kind: "time", grain: "month", ops: TIME }),
  ],
};
