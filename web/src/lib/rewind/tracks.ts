import { tracksApi } from "@/lib/api/endpoints";
import type { ApiTrack } from "@/lib/api/types";

const BATCH = 200;

/** Loads tracks by id, in the given order, 200 per request. Removed or hidden tracks are left out. */
export async function loadTracks(ids: string[]): Promise<ApiTrack[]> {
  const out: ApiTrack[] = [];
  for (let i = 0; i < ids.length; i += BATCH) {
    const page = await tracksApi.byIds(ids.slice(i, i + BATCH));
    out.push(...page.items);
  }
  return out;
}
