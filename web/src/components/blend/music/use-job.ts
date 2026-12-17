"use client";

/**
 * Sonara Blend (Phase 42), W2: follow a job of a Blend that this page started (a new playlist, a search for discoveries,
 * a cover drawn again) until it's done, also where real-time events don't arrive: `GET /blends/{id}/jobs` every two
 * seconds while it runs. `onDone` is called once when it stops running.
 */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { jobActive } from "@/components/blend/shared/job-status";
import { blendsApi } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendJob } from "@/lib/blend/types";

export const JOB_POLL_MS = 2000;

export function useFollowedJob(blendId: string, start: BlendJob | null, onDone?: (job: BlendJob) => void): BlendJob | null {
  const query = useQuery({
    queryKey: [...blendKeys.jobs(blendId), "followed", start?.id ?? null],
    queryFn: async () => {
      const { items } = await blendsApi.jobs(blendId, 50);
      return items.find((j) => j.id === start?.id) ?? start;
    },
    enabled: Boolean(start) && jobActive(start),
    refetchInterval: (q) => (jobActive(q.state.data ?? start) ? JOB_POLL_MS : false),
    retry: false,
  });
  const job = (start && query.data && query.data.id === start.id ? query.data : start) ?? null;
  const told = useRef<string | null>(null);
  const done = useRef(onDone);
  useEffect(() => {
    done.current = onDone;
  });
  useEffect(() => {
    if (!job || jobActive(job) || told.current === job.id) return;
    told.current = job.id;
    done.current?.(job);
  }, [job]);
  return job;
}
