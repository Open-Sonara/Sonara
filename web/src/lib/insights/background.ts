/**
 * Sonara Insights (Phase 43): a question that takes too long is counted by a job on the server. This starts it, follows it
 * and gives the answer. The job goes on when the page is left; the same question asked again finds it.
 * Not desktop-synced; no `next/*` imports.
 */
import { insightsApi } from "./api";
import type { InsightsJob, InsightsQuery, InsightsResult } from "./types";

/** How long to wait between looking (the last one repeats). */
const PAUSES_MS = [1000, 2000, 3000, 5000];
/** A job counts for two minutes at most; the rest is waiting for its turn. */
const GIVE_UP_MS = 15 * 60_000;

export interface BackgroundOptions {
  onStep?: (job: InsightsJob) => void;
  sleep?: (ms: number) => Promise<void>;
  now?: () => number;
}

export class CountingFailed extends Error {
  constructor(
    message: string,
    readonly job: InsightsJob,
  ) {
    super(message);
    this.name = "CountingFailed";
  }
}

export async function countInBackground<M extends string, D extends string>(query: InsightsQuery<M, D>, options: BackgroundOptions = {}): Promise<InsightsResult<M, D>> {
  const { onStep, sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)), now = Date.now } = options;
  const since = now();
  let { job } = await insightsApi.queue(query);
  for (let round = 0; job.status !== "completed"; round += 1) {
    onStep?.(job);
    if (job.status === "failed") throw new CountingFailed(job.error ?? "This couldn’t be counted.", job);
    if (job.status === "cancelled") throw new CountingFailed("Counting was stopped.", job);
    if (now() - since > GIVE_UP_MS) throw new CountingFailed("This is still waiting for its turn. Ask again later: the same question finds its answer.", job);
    await sleep(PAUSES_MS[Math.min(round, PAUSES_MS.length - 1)]);
    job = await insightsApi.job(job.id);
  }
  return insightsApi.jobResult<M, D>(job.id);
}
