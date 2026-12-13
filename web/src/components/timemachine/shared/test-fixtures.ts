/**
 * Sonara Time Machine (Phase 41): items for unit tests (not used by the app). `tmItem(2)` is a playable item at
 * position 2 with track `t2` (`key` `t:t2`); `tmReference(3, "deleted")` a reference at position 3.
 */
import type { ApiTrack } from "@/lib/api/types";
import type { TimeMachineItem } from "@/lib/timemachine/types";

export function tmTrack(id: string, over: Partial<ApiTrack> = {}): ApiTrack {
  return {
    id,
    title: `Song ${id}`,
    artists: [{ id: `artist-${id}`, name: `Artist ${id}` }],
    album: { id: `album-${id}`, title: `Album ${id}` },
    album_artist: null,
    duration_ms: 200_000,
    track_number: null,
    disc_number: null,
    year: null,
    explicit: false,
    version_tags: [],
    version_types: [],
    artwork_url: null,
    stream_url: `/api/v1/tracks/${id}/stream`,
    added_at: "2024-01-01T00:00:00Z",
    format: null,
    ...over,
  } as ApiTrack;
}

export function tmItem(position: number, over: Partial<TimeMachineItem> = {}): TimeMachineItem {
  const id = `t${position}`;
  return { position, key: `t:${id}`, kind: "memory", track: tmTrack(id), reference: null, evidence: { kinds: ["played"] }, substitution: null, played_at: null, playable: true, ...over };
}

export function tmReference(position: number, reason = "deleted", over: Partial<TimeMachineItem> = {}): TimeMachineItem {
  return tmItem(position, {
    key: `s:${String(position).padStart(32, "0")}`,
    kind: "reference",
    track: null,
    playable: false,
    reference: { title: `Gone ${position}`, artist: `Someone ${position}`, album: `Old album ${position}`, external_recording_id: null, reason, reason_label: "" },
    ...over,
  });
}
