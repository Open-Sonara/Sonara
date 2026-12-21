/**
 * Mappings: something in the music moves a number of the scene. In order: sensitivity, threshold, inversion, curve,
 * then attack and release (last, so that nothing jumps faster than they say, whatever the curve), then the range.
 */
import type { AnalysisFrame } from "../analysis/frame";
import { glide } from "../analysis/features";
import { curve } from "./curves";
import type { LiveScene, Slot } from "./live";
import { sourceById, type AudioSource, type SourceMoment } from "./sources";
import type { Mapping } from "./types";

/** 0–1 in, 0–1 out, before attack and release. */
export function shape(mapping: Pick<Mapping, "sensitivity" | "threshold" | "invert" | "curve">, raw: number): number {
  let x = raw * mapping.sensitivity;
  x = x > 0 ? (x < 1 ? x : 1) : 0;
  const t = mapping.threshold;
  if (t > 0) x = x < t ? 0 : (x - t) / (1 - t);
  if (mapping.invert) x = 1 - x;
  return curve(mapping.curve, x);
}

/** What a mapping makes of a target's own value. */
export function combine(mapping: Pick<Mapping, "mode" | "min" | "max">, base: number, level: number): number {
  const value = mapping.min + (mapping.max - mapping.min) * level;
  return mapping.mode === "add" ? base + value : mapping.mode === "multiply" ? base * value : value;
}

interface Run {
  mapping: Mapping;
  slot: Slot;
  source: AudioSource;
  moment: SourceMoment;
  level: number;
  fresh: boolean;
}

export class MappingRunner {
  private readonly runs: Run[] = [];

  constructor(mappings: readonly Mapping[], scene: LiveScene) {
    for (const mapping of mappings) {
      const slot = scene.slot(mapping.target);
      const source = sourceById(mapping.source);
      if (!mapping.enabled || !slot || !source || !slot.spec.animatable) continue;
      this.runs.push({ mapping, slot, source, moment: { time: 0, band: mapping.band }, level: 0, fresh: true });
    }
  }

  /** The slots that are written every frame. */
  get slots(): Slot[] {
    return this.runs.map((r) => r.slot);
  }

  /** `calm` ≥ 0: attack and release are at least this long (reduced flashing). */
  apply(frame: AnalysisFrame, dt: number, time: number, calmMs = 0): void {
    for (let i = 0; i < this.runs.length; i += 1) {
      const run = this.runs[i];
      const { mapping, slot, source } = run;
      run.moment.time = time;
      const raw = source.read(frame, run.moment);
      const wanted = shape(mapping, source.kind === "signed" ? (raw + 1) / 2 : raw);
      if (run.fresh) run.level = source.kind === "event" ? 0 : wanted;
      else {
        const ms = wanted > run.level ? mapping.attack : mapping.release;
        run.level += (wanted - run.level) * glide(dt, Math.max(ms, calmMs) / 1000 / 2.2);
      }
      run.fresh = false;
      const now = slot.reader.values()[slot.key];
      slot.reader.write(slot.key, combine(mapping, typeof now === "number" ? now : 0, run.level));
    }
  }
}
