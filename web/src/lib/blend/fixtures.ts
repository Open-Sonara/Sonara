/**
 * Sonara Blend (Phase 42): answers for unit tests (only tests import this). `blendDetail()` is a Blend of two people seen
 * by its owner; pass what differs. `blendItem(2)` is a playable track `t2` (key `t:t2`) in the generated section with a
 * reason; `blendReference(3)` one that can't be played (`not_imported`, an `x:` key).
 */
import type { ApiTrack } from "@/lib/api/types";
import type { BlendTrackItem } from "./items";
import type { Blend, BlendAccess, BlendDetail, BlendRole, BlendSettings } from "./types";

const NEEDS = ["view", "vote", "suggest", "curate", "approve", "take_part", "generate", "invite", "guest_links", "configure", "manage_members", "manage_admins", "transfer", "delete"] as const;

export function blendAccess(allowed: readonly (keyof BlendAccess)[] = NEEDS): BlendAccess {
  return Object.fromEntries(NEEDS.map((need) => [need, allowed.includes(need)])) as BlendAccess;
}

export const BLEND_ID = "b1e4d000-0000-4000-8000-000000000001";

export function blendRow(over: Partial<Blend> = {}): Blend {
  return {
    id: BLEND_ID,
    name: "Road trip",
    description: "",
    type: "group",
    status: "active",
    mode: "balanced",
    weighting: "equal",
    artwork_url: null,
    cover_urls: [],
    participants: 2,
    guests: 0,
    viewers: 0,
    people: [
      { name: "You", color: 0, you: true, role: "owner" },
      { name: "Ben", color: 1, you: false, role: "participant" },
    ],
    role: "owner",
    access: blendAccess(),
    generating: false,
    has_playlist: false,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    expires_at: null,
    archived_at: null,
    last_generated_at: null,
    next_refresh_at: null,
    ...over,
  };
}

export const blendSettings: BlendSettings = {
  mode: "balanced",
  weighting: "equal",
  rules: {
    length: { unit: "tracks", value: 50 },
    familiarity: 70,
    allow_unfamiliar: true,
    pools: { shared_favorites: 3, own_favorites: 3, recent: 2, forgotten: 1, similar_artists: 2, related_recordings: 1, discoveries: 2, bridges: 1, exploration: 0 },
    artist_max: 3,
    album_max: 2,
    versions: { one_per_work: true, choice: "collective", exclude: [] },
    content: { explicit: "any", genres: { include: [], exclude: [] }, languages: { include: [], exclude: [] }, decades: [], artists_exclude: [] },
    max_track_age_days: null,
    no_repeat_days: 14,
    turnover: { min: 0, max: 100 },
    availability: "everyone",
    order: "smooth",
    sound: { energy_min: null, danceability_min: null, bpm_min: null, bpm_max: null },
    bridges: true,
    nostalgia: null,
    external_discoveries: false,
    extensions: [],
  },
  voting: { enabled: true, rule: "none", threshold: { unit: "votes", value: 2 }, applies_to: "suggestions", open_days: 7, anonymous_vetoes: true },
  refresh: { cadence: "weekly", weekday: 0, day: 1, hour: 6, on_join: true, on_leave: true, on_taste_change: true, on_new_music: false },
  permissions: {},
  sharing_request: { artists: true, tracks: true, genres: true, history: true, statistics: true, attribution: true, historical: true, compatibility: true, explicit_preference: true, private_sessions: false, modules: false },
  library: { fill_shared_favorites: true, fill_discoveries: true, fill_archive: true },
  artwork: { mode: "auto", layout: "mosaic", show_title: true, template_id: null },
};

export function blendDetail(over: Partial<BlendDetail> = {}): BlendDetail {
  const roles = Object.fromEntries(["owner", "administrator", "curator", "participant", "viewer", "guest"].map((role) => [role, blendAccess(role === "owner" ? NEEDS : ["view"])])) as Record<BlendRole, BlendAccess>;
  return {
    ...blendRow(over),
    version: 1,
    timezone: "UTC",
    allow_guests: false,
    guests_available: false,
    settings: blendSettings,
    labels: { genres: {}, artists: {} },
    roles,
    capacity: 12,
    min_participants: 2,
    snapshot: null,
    outdated: [],
    job: null,
    last_error: null,
    me: {
      member_id: "b1e4d000-0000-4000-8000-0000000000a1",
      role: over.role ?? "owner",
      color: 0,
      anonymous: false,
      joined_at: "2026-12-01T10:00:00Z",
      consent_outdated: false,
      keep_playlist: false,
      playlist_id: null,
      in_library: true,
    },
    ...over,
  };
}

export function blendTrack(id: string, over: Partial<ApiTrack> = {}): ApiTrack {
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

export function blendItem(n: number, over: Partial<BlendTrackItem> = {}): BlendTrackItem {
  const id = `t${n}`;
  return {
    id: `e000000${n}-0000-4000-8000-000000000000`,
    key: `t:${id}`,
    track: blendTrack(id),
    reference: null,
    availability: { code: "local", label: "In your library" },
    playable: true,
    reason: { code: "member_favorite", text: `Ben plays Artist ${id} a lot`, people: [{ member_id: "b1e4d000-0000-4000-8000-0000000000b2", name: "Ben", color: 1, you: false }] },
    section: "generated",
    pinned: false,
    added_at: "2026-12-01T10:00:00Z",
    substitute: null,
    new: false,
    ...over,
  };
}

export function blendReference(n: number, over: Partial<BlendTrackItem> = {}): BlendTrackItem {
  return blendItem(n, {
    key: `x:0000000${n}-0000-4000-8000-00000000000${n}`,
    track: null,
    playable: false,
    availability: { code: "external", label: "Not in your library" },
    reference: { title: `Gone ${n}`, artist: `Someone ${n}`, album: `Old album ${n}`, external_recording_id: `0000000${n}-0000-4000-8000-00000000000${n}`, reason: "not_imported", reason_label: "Not in your library" },
    ...over,
  });
}
