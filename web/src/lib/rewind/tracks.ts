import { tracksApi } from "@/lib/api/endpoints";
import type { ApiTrack } from "@/lib/api/types";

/**
 * Loads tracks by id, a few at a time, in the given order. Tracks that can't be loaded (removed since,
 * or hidden by content restrictions) are left out. There is no batch endpoint, so this is bounded.
 */
export async function loadTracks(ids: string[], { concurrency = 6, signal }: { concurrency?: number; signal?: AbortSignal } = {}): Promise<ApiTrack[]> {
  const out: (ApiTrack | null)[] = new Array(ids.length).fill(null);
  let next = 0;
  const worker = async () => {
    while (next < ids.length) {
      if (signal?.aborted) return;
      const i = next++;
      try {
        out[i] = await tracksApi.get(ids[i]);
      } catch {
        out[i] = null;
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(concurrency, ids.length) }, worker));
  return out.filter((t): t is ApiTrack => t !== null);
}
