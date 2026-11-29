import { tracksApi } from "@/lib/api/endpoints";
import { toPlayerTrack } from "@/lib/library/track-mapping";
import { usePlayerStore } from "@/stores/player-store";

/**
 * The queue keeps its own copies of tracks (saved in the browser), and a track's details can change on the server: an
 * edit, a cover found later, a background re-credit. Read the queue again (the current track first) so the player, the
 * queue, the side panel and remotes show what the library says now. Playback isn't touched; a failure leaves the
 * queue as it was.
 */
export async function refreshQueuedTracks(): Promise<void> {
  const { queue, index } = usePlayerStore.getState();
  const current = queue[index]?.track.id;
  const ids = [...new Set([...(current ? [current] : []), ...queue.map((e) => e.track.id)])].slice(0, 200);
  if (ids.length === 0) return;
  try {
    const { items } = await tracksApi.byIds(ids);
    usePlayerStore.getState().updateTracks(items.map(toPlayerTrack));
  } catch {
    // Kept as it was.
  }
}

/** One track of the queue read again (when it starts playing). */
export async function refreshQueuedTrack(id: string): Promise<void> {
  try {
    usePlayerStore.getState().updateTracks([toPlayerTrack(await tracksApi.get(id))]);
  } catch {
    // Kept as it was.
  }
}
