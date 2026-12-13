/**
 * Sonara Time Machine (Phase 41), W3: a soundtrack for one period (an era or a life chapter), made through the
 * soundtracks API (`POST /timemachine/mixes/generate` with `periods: ["era:<id>"]` or `["chapter:<id>"]`). Generating
 * makes a real soundtrack the person keeps (it also appears under Soundtracks); the page remembers which one it made
 * in its address (`?soundtrack=<id>`), so nothing is generated just by opening a page. Long reads answer 202 with a
 * job; the soundtrack follows when the job is done (`timemachine.mix.ready`). Keys sit under `timeMachineKeys.mixes`.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { timeMachineKeys } from "./realtime";
import type { CoverageState, TimeMachineItem, TimeMachineJob, TimeMachineWarning } from "./types";

export type SoundtrackStrategy = "most_played" | "representative" | "first_discoveries" | "deep_cuts" | "chronological";

export const SOUNDTRACK_STRATEGIES: { strategy: SoundtrackStrategy; label: string; description: string }[] = [
  { strategy: "most_played", label: "Most played", description: "What you played most in this period." },
  { strategy: "representative", label: "Representative", description: "A sample weighted by how often you played each recording." },
  { strategy: "first_discoveries", label: "First known listens", description: "Recordings you first played in this period, in that order." },
  { strategy: "deep_cuts", label: "Deep cuts", description: "Less played recordings of the artists you played most." },
  { strategy: "chronological", label: "In the order you played", description: "The plays of the period, in order." },
];

export interface SoundtrackMix {
  id: UUID;
  name: string;
  strategy: string;
  periods: string[];
  created_at: ISODateTime;
}

export interface SoundtrackSnapshot {
  id: UUID;
  number: number;
  generated_at: ISODateTime;
  coverage: {
    state: CoverageState | string;
    periods?: { spec: string; label: string; start_day: string; end_day: string; state: string; warnings: TimeMachineWarning[] }[];
    warnings: TimeMachineWarning[];
    notes?: { code: string; message: string }[];
  };
  counts: { entries: number; references: number; playable: number; hidden: number; recommendations?: number };
  items: TimeMachineItem[];
  total: number;
  hidden: number;
}

export interface Soundtrack {
  mix: SoundtrackMix;
  snapshot: SoundtrackSnapshot;
}

export type GenerateAnswer = Soundtrack | { job: TimeMachineJob };

export const soundtrackKeys = {
  mix: (id: string) => [...timeMachineKeys.mixes, "period-soundtrack", id] as const,
};

export const soundtrackApi = {
  generate: (body: { period: string; strategy: SoundtrackStrategy; name: string; max_tracks?: number }) =>
    api.post<GenerateAnswer>("/timemachine/mixes/generate", { strategy: body.strategy, periods: [body.period], name: body.name.slice(0, 200), max_tracks: body.max_tracks ?? 50 }),
  get: (id: UUID) => api.get<Soundtrack>(`/timemachine/mixes/${id}`),
  save: (id: UUID, body: { snapshot?: number; name?: string }) =>
    api.post<{ playlist_id: UUID; added: number; unmatched: number; skipped: { position: number; title: string | null; reason: string }[]; hidden: number }>(
      `/timemachine/mixes/${id}/save`,
      body,
    ),
};

export function isJobAnswer(answer: GenerateAnswer): answer is { job: TimeMachineJob } {
  return "job" in answer && Boolean((answer as { job?: unknown }).job);
}

/** The mix a finished `mix` job made (its `result.mix_id`), or null. */
export function jobMixId(job: Pick<TimeMachineJob, "status" | "result">): string | null {
  if (job.status !== "completed") return null;
  const id = job.result?.mix_id;
  return typeof id === "string" && id ? id : null;
}

/** "Soundtrack of <name>" kept within the soundtrack name limit. */
export function soundtrackName(periodName: string): string {
  return `Soundtrack of ${periodName}`.slice(0, 200);
}
