/**
 * Older documents → the current version, one step per version. Steps work on raw data (nothing is checked yet) and must
 * not throw on nonsense; normalize.ts checks the result.
 */
import { PRESET_VERSION, TIMELINE_VERSION } from "./types";

type Raw = Record<string, unknown>;
type Step = (doc: Raw) => Raw;

/** `PRESET_STEPS[1]` turns version 1 into version 2. */
const PRESET_STEPS: Record<number, Step> = {};
const TIMELINE_STEPS: Record<number, Step> = {};

export type Migrated = { doc: Raw } | { problem: "newer_version" | "wrong_version" };

function run(raw: Raw, steps: Record<number, Step>, current: number): Migrated {
  const { version } = raw;
  if (typeof version !== "number" || !Number.isInteger(version) || version < 1) return { problem: "wrong_version" };
  if (version > current) return { problem: "newer_version" };
  let doc = raw;
  for (let v = version; v < current; v += 1) doc = { ...steps[v](doc), version: v + 1 };
  return { doc };
}

export const migratePreset = (raw: Raw): Migrated => run(raw, PRESET_STEPS, PRESET_VERSION);
export const migrateTimeline = (raw: Raw): Migrated => run(raw, TIMELINE_STEPS, TIMELINE_VERSION);
