/**
 * Choreography: values and changes at places in a recording. Evaluated by position, never by a clock of its own, so
 * pausing, seeking, repeating and other speeds just work.
 */
import { curve } from "./curves";
import type { TimelineDocument, TimelineKey, TimelineTrack } from "./types";

/** Who takes what a timeline says. */
export interface TimelineSink {
  /** A mapping target gets a value. */
  value(target: string, value: number): void;
  /** The preset, palette or transition that applies here; called only when it changes. */
  choice(target: ChoiceTarget, value: string): void;
}

export type ChoiceTarget = "preset" | "palette" | "transition";
export const CHOICE_TARGETS: readonly ChoiceTarget[] = ["preset", "palette", "transition"];

export const TIMELINE_EASES = ["linear", "hold", "ease", "square", "sqrt", "exp", "smoothstep"] as const;

export const MARKER_KINDS = [
  { id: "intro", label: "Introduction" },
  { id: "verse", label: "Verse" },
  { id: "chorus", label: "Chorus" },
  { id: "bridge", label: "Bridge" },
  { id: "breakdown", label: "Breakdown" },
  { id: "instrumental", label: "Instrumental" },
  { id: "outro", label: "Outro" },
  { id: "energy", label: "Change of energy" },
  { id: "drop", label: "Drop" },
  { id: "quiet", label: "Quiet part" },
  { id: "section", label: "Section" },
  { id: "custom", label: "Other" },
] as const;

const isChoice = (target: string): target is ChoiceTarget => (CHOICE_TARGETS as readonly string[]).includes(target);

/** The key at or before `time` (−1 before the first). `near`: where to look first, usually the last answer. */
export function keyAt(keys: readonly TimelineKey[], time: number, near = 0): number {
  if (near >= 0 && near < keys.length && keys[near].time <= time && (near + 1 >= keys.length || keys[near + 1].time > time)) return near;
  let lo = 0;
  let hi = keys.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (keys[mid].time <= time) lo = mid + 1;
    else hi = mid;
  }
  return lo - 1;
}

/** A numeric track's value at a time: held before the first and after the last key. */
export function valueAt(keys: readonly TimelineKey[], time: number, near = 0): number | null {
  if (!keys.length) return null;
  const i = keyAt(keys, time, near);
  const a = keys[Math.max(0, i)];
  const b = keys[i + 1];
  if (typeof a.value !== "number") return null;
  if (i < 0 || !b || typeof b.value !== "number" || b.ease === "hold" || b.time <= a.time) return a.value;
  return a.value + (b.value - a.value) * curve(b.ease, (time - a.time) / (b.time - a.time));
}

interface Run {
  track: TimelineTrack;
  near: number;
  last: string | null;
}

export class TimelineRunner {
  private readonly runs: Run[];

  constructor(doc: Pick<TimelineDocument, "tracks">) {
    this.runs = doc.tracks.filter((t) => t.enabled && t.keys.length > 0).map((track) => ({ track, near: 0, last: null }));
  }

  /** The mapping targets it moves. */
  get targets(): string[] {
    return this.runs.filter((r) => !isChoice(r.track.target)).map((r) => r.track.target);
  }

  /** Puts the values for `position` (seconds) into the sink. */
  evaluate(position: number, sink: TimelineSink): void {
    for (let i = 0; i < this.runs.length; i += 1) {
      const run = this.runs[i];
      const { keys, target } = run.track;
      run.near = Math.max(0, keyAt(keys, position, run.near));
      if (isChoice(target)) {
        const key = keys[run.near];
        if (key.time > position || typeof key.value !== "string" || key.value === run.last) continue;
        run.last = key.value;
        sink.choice(target, key.value);
      } else {
        const value = valueAt(keys, position, run.near);
        if (value !== null) sink.value(target, value);
      }
    }
  }

  /** Says every choice again, for instance after the scene was built anew. */
  repeat(): void {
    for (const run of this.runs) run.last = null;
  }
}
