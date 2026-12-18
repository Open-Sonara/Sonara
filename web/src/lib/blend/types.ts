/**
 * Sonara Blend (Phase 42): the shapes of the foundation's `/api/v1/blends` answers (docs/API.md, "Blends") and the ones
 * every Blend page shares (a track of a Blend, its reason, a person). Each web builder adds the types of their own pages
 * in their own module next to this one. The words for codes (types, modes, roles, switches…) come from
 * `GET /blends/options`: never write a copy here.
 * Not desktop-synced; no `next/*` imports.
 */
import type { ApiTrack, ISODateTime, UUID } from "@/lib/api/types";

export type BlendStatus = "active" | "paused" | "archived" | "expired";
export type BlendRole = "owner" | "administrator" | "curator" | "participant" | "viewer" | "guest";

/** What the person asking may do in this Blend now (decided by the server; the website only shows and hides by it). */
export type BlendNeed =
  | "view"
  | "vote"
  | "suggest"
  | "curate"
  | "approve"
  /** Take part with one's music: start challenges and reconstructions, join a goal (not viewers). */
  | "take_part"
  | "generate"
  | "invite"
  | "guest_links"
  | "configure"
  | "manage_members"
  | "manage_admins"
  | "transfer"
  | "delete";
export type BlendAccess = Record<BlendNeed, boolean>;

/** Someone in a Blend, for lists of Blends. `color` is 0–11 (null: anonymous). */
export interface BlendFace {
  name: string;
  color: number | null;
  you: boolean;
  role: BlendRole;
}

/** A Blend in a list (`GET /blends`). */
export interface Blend {
  id: UUID;
  name: string;
  description: string;
  type: string;
  status: BlendStatus;
  mode: string;
  weighting: string;
  artwork_url: string | null;
  /** Up to four album covers for a mosaic while it has no cover of its own. */
  cover_urls: string[];
  /** Whose taste may count, guests included; viewers come on top. */
  participants: number;
  guests: number;
  viewers: number;
  /** At most eight, the owner first. */
  people: BlendFace[];
  role: BlendRole;
  access: BlendAccess;
  generating: boolean;
  has_playlist: boolean;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  expires_at: ISODateTime | null;
  archived_at: ISODateTime | null;
  last_generated_at: ISODateTime | null;
  next_refresh_at: ISODateTime | null;
}

export interface BlendPage {
  items: Blend[];
  next_cursor: string | null;
}

/** `{code, message}`: why a playlist may be less than expected (`registry.WARNINGS` on the server). */
export interface BlendWarning {
  code: string;
  message: string;
}

export interface BlendFailure {
  code: string;
  message: string;
  hint: string;
  at: ISODateTime;
}

export type BlendJobStatus = "queued" | "running" | "waiting" | "completed" | "failed" | "cancelled" | "superseded";

export interface BlendJob {
  id: UUID;
  blend_id: UUID | null;
  kind: string;
  label: string;
  status: BlendJobStatus;
  trigger: string | null;
  origin: "user" | "system" | "flow";
  yours: boolean;
  step: string | null;
  waiting_for: string | null;
  progress: Record<string, unknown>;
  result: Record<string, unknown>;
  error: string | null;
  cancel_requested: boolean;
  can_cancel: boolean;
  next_attempt_at: ISODateTime | null;
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

/** The switches a person shares by, keyed by their id (`BlendOptions.switches`). */
export type BlendSharing = Record<string, boolean>;

/** What creating, joining and "My privacy" send: every switch, chosen by the person (the server refuses a missing one). */
export interface BlendChoices {
  sharing: BlendSharing;
  anonymous: boolean;
  history_from?: string | null;
}

export interface BlendRules {
  length: { unit: "tracks" | "minutes"; value: number };
  familiarity: number;
  allow_unfamiliar: boolean;
  pools: Record<string, number>;
  artist_max: number;
  album_max: number;
  versions: { one_per_work: boolean; choice: "collective" | "both"; exclude: string[] };
  content: {
    explicit: "any" | "clean_only";
    genres: { include: UUID[]; exclude: UUID[] };
    languages: { include: string[]; exclude: string[] };
    decades: number[];
    artists_exclude: UUID[];
  };
  max_track_age_days: number | null;
  no_repeat_days: number;
  turnover: { min: number; max: number };
  availability: string;
  order: string;
  sound: { energy_min: number | null; danceability_min: number | null; bpm_min: number | null; bpm_max: number | null };
  bridges: boolean;
  nostalgia: { from_year: number | null; to_year: number | null } | null;
  external_discoveries: boolean;
  extensions: { module_id: string; key: string; config: Record<string, unknown> }[];
}

export interface BlendSettings {
  mode: string;
  weighting: string;
  rules: BlendRules;
  voting: {
    enabled: boolean;
    rule: string;
    threshold: { unit: "votes" | "percent"; value: number };
    applies_to: "suggestions" | "discoveries" | "everything";
    open_days: number;
    anonymous_vetoes: boolean;
  };
  refresh: {
    cadence: string;
    weekday: number;
    day: number;
    hour: number;
    on_join: boolean;
    on_leave: boolean;
    on_taste_change: boolean;
    on_new_music: boolean;
  };
  permissions: Record<string, Record<string, boolean>>;
  sharing_request: BlendSharing;
  library: { fill_shared_favorites: boolean; fill_discoveries: boolean; fill_archive: boolean };
  artwork: { mode: "auto" | "generated" | "template" | "uploaded"; layout: "mosaic" | "initials" | "artists" | "gradient"; show_title: boolean; template_id: UUID | null };
}

/** One Blend (`GET /blends/{id}`). */
export interface BlendDetail extends Blend {
  version: number;
  timezone: string;
  allow_guests: boolean;
  /** Whether this server has guests turned on at all. */
  guests_available: boolean;
  settings: BlendSettings;
  /** Names for the genre and artist ids in `settings.rules.content`. */
  labels: { genres: Record<UUID, string>; artists: Record<UUID, string> };
  /** The whole role matrix with the owner's changes. */
  roles: Record<BlendRole, BlendAccess>;
  capacity: number;
  min_participants: number;
  snapshot: { id: UUID; number: number; kind: string; trigger: string; created_at: ISODateTime; warnings: BlendWarning[] } | null;
  /** Why the playlist is out of date (trigger ids); empty when it isn't. */
  outdated: string[];
  /** The generation in progress. */
  job: BlendJob | null;
  last_error: BlendFailure | null;
  me: {
    member_id: UUID;
    role: BlendRole;
    color: number;
    anonymous: boolean;
    joined_at: ISODateTime;
    /** The Blend asks for more than when you agreed: you share what you shared until you confirm. */
    consent_outdated: boolean;
    keep_playlist: boolean;
    playlist_id: UUID | null;
    /** False: you took the Blend out of Your Library (`PUT /me/library/items?key=blend:<id>` puts it back). */
    in_library: boolean;
  } | null;
}

export interface BlendLabel {
  id: string;
  label: string;
  description: string;
}

/** `GET /blends/options`: every choice with its words. */
export interface BlendOptions {
  types: (BlendLabel & { min_participants: number; max_participants: number | null; defaults: BlendSettings })[];
  statuses: BlendLabel[];
  modes: BlendLabel[];
  weightings: BlendLabel[];
  pools: BlendLabel[];
  availability: BlendLabel[];
  orders: BlendLabel[];
  cadences: BlendLabel[];
  veto_rules: BlendLabel[];
  roles: BlendLabel[];
  needs: { id: BlendNeed; label: string }[];
  switches: (BlendLabel & { default: boolean })[];
  compatibility_categories: BlendLabel[];
  notification_kinds: (BlendLabel & { default: boolean })[];
  triggers: { id: string; label: string }[];
  job_kinds: { id: string; label: string }[];
  colors: number;
  limits: {
    max_participants: number;
    max_tracks: number;
    max_blends_per_person: number;
    manual_cooldown_minutes: number;
    min_interval_hours: number;
    allow_links: boolean;
    invitation_max_days: number;
    guests_enabled: boolean;
    guests_per_blend: number;
    guest_max_days: number;
    external_discovery: boolean;
    advanced_analysis: boolean;
  };
  timezone: string;
  can_create: boolean;
}

/** `GET/PUT /blends/preferences` (PUT takes any subset; `sharing` and `notify` switch by switch). */
export interface BlendPreferences {
  allow_invites: boolean;
  sharing: BlendSharing;
  notify: Record<string, boolean>;
  quiet_hours: { enabled: boolean; start: string; end: string };
  modules: string[];
}

export interface BlendCreate {
  name: string;
  type: string;
  choices: BlendChoices;
  description?: string;
  timezone?: string;
  expires_at?: ISODateTime | null;
  allow_guests?: boolean;
  settings?: Record<string, unknown>;
}

/** `PATCH /blends/{id}`: objects in `settings` are merged, lists and values replace. */
export interface BlendUpdate {
  expected_version?: number;
  name?: string;
  type?: string;
  description?: string;
  timezone?: string;
  expires_at?: ISODateTime | null;
  allow_guests?: boolean;
  paused?: boolean;
  settings?: Record<string, unknown>;
}

/** A person beside something in a Blend ("A participant" without id and color when they aren't named to you). */
export interface BlendPerson {
  member_id: UUID | null;
  name: string;
  color: number | null;
  you: boolean;
}

/** Someone in the list of who is in a Blend. */
export interface BlendParticipant extends BlendPerson {
  member_id: UUID;
  anonymous: boolean;
  kind: "user" | "guest";
  role: BlendRole;
}

/** A track of a Blend as the person asking sees it (every list of tracks has these). */
export interface BlendItem {
  id: UUID | null;
  /** `t:<track id>`, `x:<external recording id>` or `s:<hash>`. */
  key: string;
  track: ApiTrack | null;
  /** When it can't be played: what is known about it and why. */
  reference: { title: string | null; artist: string | null; album: string | null; external_recording_id: UUID | null; reason: string; reason_label: string } | null;
  availability: { code: "local" | "remote" | "external" | "unavailable"; label: string };
  playable: boolean;
  /** Why it's here, as one sentence; `people` are the ones it mentions. */
  reason: { code: string; text: string; people: BlendPerson[] } | null;
  section: "curated" | "generated" | null;
  pinned: boolean;
  added_at: ISODateTime | null;
}

/** A list of tracks. `hidden`: how many your restrictions hide. */
export interface BlendTracks {
  items: BlendItem[];
  hidden: number;
  skipped: number;
  warnings: BlendWarning[];
}
