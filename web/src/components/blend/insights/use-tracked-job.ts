"use client";

/**
 * Sonara Blend (Phase 42), W3: follows a job this page started (a reconstruction, a challenge whose questions extensions
 * write) until it ends, then calls `onDone` once. It looks every two seconds; a `blend.job.updated` event refreshes it
 * sooner (the key is under `blendKeys.jobs`).
 */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { blendsApi } from "@/lib/blend/api";
import { jobRunning } from "@/lib/blend/history";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendJob } from "@/lib/blend/types";

export function useTrackedJob(blendId: string, started: BlendJob | null, onDone: (job: BlendJob) => void): BlendJob | null {
  const reported = useRef<string | null>(null);
  const query = useQuery({
    queryKey: [...blendKeys.jobs(blendId), "tracked", started?.id ?? ""],
    queryFn: async () => (await blendsApi.jobs(blendId, 20)).items.find((j) => j.id === started?.id) ?? null,
    enabled: started !== null,
    refetchInterval: (q) => (jobRunning(q.state.data ?? started) ? 2000 : false),
  });
  const job = started ? (query.data && query.data.id === started.id ? query.data : started) : null;
  useEffect(() => {
    if (job && !jobRunning(job) && reported.current !== job.id) {
      reported.current = job.id;
      onDone(job);
    }
  }, [job, onDone]);
  return job;
}
