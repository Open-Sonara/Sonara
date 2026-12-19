/**
 * Sonara Insights (Phase 43), W1: one session as a strip: every play where it was in time and as long as it was heard.
 * Not desktop-synced; no `next/*` imports.
 */
import type { PlayedRecording } from "./types";

export interface StripPlay {
  play: PlayedRecording;
  /** Milliseconds since the session began. */
  from: number;
  to: number;
  /** 0 to 1; null: not analysed. */
  energy: number | null;
  /** How long it was isn't known: the next play ends it. */
  open: boolean;
}

const MINUTE = 60_000;
const STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1440];

export function stripOf(plays: readonly PlayedRecording[], energies: readonly (number | null)[], start: string, end: string): { plays: StripPlay[]; length: number } {
  const zero = new Date(start).getTime();
  const last = Math.max(new Date(end).getTime() - zero, MINUTE);
  const at = plays.map((p) => Math.max(0, new Date(p.started_at).getTime() - zero));
  return {
    length: last,
    plays: plays.map((play, i) => {
      const next = at[i + 1] ?? last;
      const heard = play.wall_ms ?? play.played_ms;
      const to = heard !== null && heard > 0 ? at[i] + heard : next;
      // Two players at once, or a source that rounds its times: a play never runs into the next one.
      return { play, from: at[i], to: Math.max(at[i], Math.min(to, next > at[i] ? next : to, last)), energy: energies[i] ?? null, open: heard === null || heard <= 0 };
    }),
  };
}

/** Full minutes of the clock to write under the strip, at most `most` of them, in milliseconds since the start. */
export function stripTicks(start: string, length: number, most: number): number[] {
  const zero = new Date(start).getTime();
  const step = (STEPS.find((s) => length / (s * MINUTE) <= Math.max(1, most)) ?? 1440) * MINUTE;
  const out: number[] = [];
  for (let t = Math.ceil(zero / step) * step - zero; t <= length; t += step) out.push(t);
  return out;
}
