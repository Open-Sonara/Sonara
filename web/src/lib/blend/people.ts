/**
 * Sonara Blend (Phase 42), W1: people in a Blend (docs/API.md, "People, invitations and privacy"): finding and inviting
 * people, links, invitations to you, what joining shares (the consent and a preview of your own data), joining and
 * leaving, who is in a Blend, roles, weights, handing over, and "My privacy".
 *
 * `member_id` of a member is for calls only: it never goes into the page (no `data-*`, no links, no `value` of a form
 * control). Anonymous people have one in `/members` too.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { blendKeys } from "./keys";
import type { BlendChoices, BlendDetail, BlendJob, BlendPerson, BlendRole, BlendSharing, BlendWarning } from "./types";

// --- shapes ---------------------------------------------------------------------------------------------------------

/** Someone of this server who can be invited (`GET /blends/people`). */
export interface InvitablePerson {
  id: UUID;
  username: string;
  name: string;
}

/** An invitation waiting for an answer, for whoever looks after it (`GET /blends/{id}/invitations`). */
export interface SentInvitation {
  id: UUID;
  link: boolean;
  /** Null for a link. */
  person: InvitablePerson | null;
  role: BlendRole;
  message: string | null;
  by: BlendPerson | null;
  /** Links only. */
  uses: number | null;
  max_uses: number | null;
  /** False: it refuses everybody now (its maker may not invite anymore, links were turned off…). */
  works: boolean;
  created_at: ISODateTime;
  expires_at: ISODateTime;
}

export interface BlendInvitations {
  items: SentInvitation[];
  /** The roles you may give. */
  roles: BlendRole[];
  /** Whether the server allows links. */
  links: boolean;
  max_hours: number;
  default_hours: number;
}

/** `POST /blends/{id}/invitations` and `…/resend`: the only answer with a link's address. */
export interface MadeInvitation {
  invitation: SentInvitation;
  token: string | null;
  /** `/blends/join/{token}` for a link; null for a person. */
  path: string | null;
}

export interface InvitationIn {
  user_id?: UUID;
  role?: BlendRole;
  message?: string;
  expires_in_hours?: number;
  /** Links only; null: as many as there is room for. */
  max_uses?: number | null;
}

/** An invitation to you. `id` is null for a link. */
export interface MyInvitation {
  id: UUID | null;
  link: boolean;
  role: BlendRole;
  message: string | null;
  from: BlendPerson | null;
  expires_at: ISODateTime;
}

/** What a Blend you're invited to is, before you share anything. */
export interface InvitedBlend {
  id: UUID;
  name: string;
  description: string;
  type: string;
  status: string;
  artwork_url: string | null;
  expires_at: ISODateTime | null;
  participants: number;
  guests: number;
  viewers: number;
  /** Names of those who show theirs (not yours). */
  people: string[];
  capacity: number;
  /** No place for the role of the invitation. */
  full: boolean;
  rules: {
    mode: string;
    weighting: string;
    length: { unit: "tracks" | "minutes"; value: number };
    familiarity: number;
    availability: string;
    explicit: "any" | "clean_only";
    external_discoveries: boolean;
    extensions: number;
    cadence: string;
    voting: { enabled: boolean; rule: string; applies_to: string };
  };
}

export interface ConsentSwitch {
  id: string;
  label: string;
  description: string;
  /** The Blend asks for it. */
  requested: boolean;
  /** What the dialog starts with. */
  suggested: boolean;
}

export interface PreviewTrack {
  key: string;
  title: string;
  artist: string | null;
}

/** Your own data as the Blend would get it with some choices. Nobody else sees it. */
export interface BlendPreview {
  status: "ready" | "building" | "none" | "nothing_shared";
  message: string;
  /** Null: without your name. */
  name?: string | null;
  enough?: boolean;
  stale?: boolean;
  artists?: { id: string; name: string }[];
  tracks?: PreviewTrack[];
  albums?: { id: string; title: string }[];
  genres?: { id: string; name: string }[];
  decades?: string[];
  languages?: string[];
  moods?: { id: string; name: string }[];
  forgotten?: PreviewTrack[];
  dislikes?: Record<string, number>;
  /** Null: the switch is off. */
  statistics?: { plays: number; plays_last_year: number; likes: number } | null;
  history?: { from: string | null; to: string | null; imported: boolean } | null;
  explicit?: string | null;
  warnings?: BlendWarning[];
}

/** What you need to decide before joining, or in "My privacy". */
export interface BlendConsent {
  consent_version: number;
  switches: ConsentSwitch[];
  suggested: BlendChoices;
  anonymity: { offered: boolean; message: string };
  notes: BlendWarning[];
  preview: BlendPreview;
}

/** `GET /blends/invitations/{token}` and `GET /blends/{id}/consent`. */
export interface BlendOffer {
  /** You're in it already. */
  member: boolean;
  invitation: MyInvitation | null;
  blend: InvitedBlend;
  consent: BlendConsent;
}

export interface JoinIn {
  consent_version: number;
  choices: BlendChoices;
  token?: string;
  viewer?: boolean;
}

/** Someone in a Blend (`GET /blends/{id}/members`). */
export interface BlendMember {
  member_id: UUID;
  /** "You"; "Participant" for people without their name. */
  name: string;
  /** Null: anonymous. */
  color: number | null;
  you: boolean;
  anonymous: boolean;
  kind: "user" | "guest";
  role: BlendRole;
  /** Null for anonymous people. */
  joined_at: ISODateTime | null;
  /** Null without `configure`, except your own. */
  weight: number | null;
  /** Their account is turned off (only shown to people who manage members). */
  away: boolean;
  can: { roles: BlendRole[]; weight: boolean; remove: boolean; take_over: boolean };
}

export interface BlendMembers {
  items: BlendMember[];
  participants: number;
  guests: number;
  viewers: number;
  capacity: number;
}

export interface ConsentRecord {
  version: number;
  sharing: BlendSharing;
  anonymous: boolean;
  history_from: string | null;
  given_at: ISODateTime;
  withdrawn_at: ISODateTime | null;
}

/** `GET/PUT /blends/{id}/privacy`: always your own. */
export interface BlendPrivacy {
  member_id: UUID;
  role: BlendRole;
  sharing: BlendSharing;
  anonymous: boolean;
  history_from: string | null;
  /** Whether anything about your taste is used now. */
  in_use: boolean;
  consented_at: ISODateTime | null;
  consent_outdated: boolean;
  consent: BlendConsent;
  records: ConsentRecord[];
}

export interface LeaveIn {
  /** Your kept copy stays as an ordinary playlist (true) or goes. */
  keep_playlist: boolean;
  /** Tracks you added go too (otherwise they stay, without your name). */
  remove_tracks: boolean;
}

// --- calls ----------------------------------------------------------------------------------------------------------

const BASE = "/blends";

export const peopleApi = {
  /** People you can invite (`blend_id`: without those who can't be invited to it; nobody is told why). */
  search: (q: string, blendId?: UUID, limit = 20) => api.get<{ items: InvitablePerson[] }>(`${BASE}/people`, { query: { q, blend_id: blendId, limit } }),
  mine: () => api.get<{ items: { invitation: MyInvitation; blend: InvitedBlend }[] }>(`${BASE}/invitations`),
  byToken: (token: string) => api.get<BlendOffer>(`${BASE}/invitations/${encodeURIComponent(token)}`),
  decline: (invitationId: UUID) => api.post<void>(`${BASE}/invitations/${invitationId}/decline`),
  preview: (choices: BlendChoices) => api.post<BlendPreview>(`${BASE}/privacy/preview`, { choices }),
  rebuildTaste: () => api.post<{ job: BlendJob }>(`${BASE}/taste/rebuild`),
  invitations: (id: UUID) => api.get<BlendInvitations>(`${BASE}/${id}/invitations`),
  invite: (id: UUID, body: InvitationIn) => api.post<MadeInvitation>(`${BASE}/${id}/invitations`, body),
  resend: (id: UUID, invitationId: UUID, hours?: number) => api.post<MadeInvitation>(`${BASE}/${id}/invitations/${invitationId}/resend`, hours ? { expires_in_hours: hours } : {}),
  revoke: (id: UUID, invitationId: UUID) => api.delete<void>(`${BASE}/${id}/invitations/${invitationId}`),
  consent: (id: UUID) => api.get<BlendOffer>(`${BASE}/${id}/consent`),
  join: (id: UUID, body: JoinIn) => api.post<BlendDetail>(`${BASE}/${id}/join`, body),
  leave: (id: UUID, body: LeaveIn) => api.post<void>(`${BASE}/${id}/leave`, body),
  privacy: (id: UUID) => api.get<BlendPrivacy>(`${BASE}/${id}/privacy`),
  savePrivacy: (id: UUID, body: BlendChoices & { consent_version: number }) => api.put<BlendPrivacy>(`${BASE}/${id}/privacy`, body),
  members: (id: UUID) => api.get<BlendMembers>(`${BASE}/${id}/members`),
  updateMember: (id: UUID, memberId: UUID, body: { role?: BlendRole; weight?: number | null }) => api.patch<BlendMembers>(`${BASE}/${id}/members/${memberId}`, body),
  removeMember: (id: UUID, memberId: UUID, removeTracks = false) => api.delete<void>(`${BASE}/${id}/members/${memberId}`, { query: { remove_tracks: removeTracks } }),
  transfer: (id: UUID, memberId: UUID) => api.post<BlendDetail>(`${BASE}/${id}/transfer`, { member_id: memberId }),
};

/** Query keys of this module, under the roots of `./keys.ts` (so `blend.*` events refresh them). */
export const peopleKeys = {
  mine: blendKeys.invitations,
  offer: (token: string) => [...blendKeys.invitations, "link", token] as const,
  consent: (id: string) => [...blendKeys.invitations, "blend", id] as const,
  members: blendKeys.members,
  invited: (id: string) => [...blendKeys.invited(id), "invitations"] as const,
  privacy: blendKeys.privacy,
  search: (q: string, id?: string) => [...blendKeys.all, "people", id ?? "", q] as const,
};

// --- choices --------------------------------------------------------------------------------------------------------

/** Choices with every switch of `ids` said (the server refuses a missing one): what `sharing` has, else off. */
export function completeChoices(ids: readonly string[], choices: Partial<BlendChoices> & { sharing?: BlendSharing }): BlendChoices {
  const sharing = Object.fromEntries(ids.map((id) => [id, choices.sharing?.[id] === true]));
  return { sharing, anonymous: choices.anonymous === true, history_from: choices.history_from ?? null };
}

/** What the dialog starts with for someone who isn't in the Blend yet: switches the Blend asks for and that are on in
 * their own defaults. Nothing else is turned on. */
export function startingSharing(ids: readonly string[], requested: BlendSharing, own: BlendSharing): BlendSharing {
  return Object.fromEntries(ids.map((id) => [id, requested[id] === true && own[id] === true]));
}

/** Whether anything about the person's taste is used with these switches (artists, tracks or genres). */
export function contributes(sharing: BlendSharing): boolean {
  return sharing.artists === true || sharing.tracks === true || sharing.genres === true;
}

/** The switches the Blend asks for that these choices leave off. */
export function notGiven(switches: readonly ConsentSwitch[], sharing: BlendSharing): ConsentSwitch[] {
  return switches.filter((s) => s.requested && sharing[s.id] !== true);
}

/** What changed in what a Blend asks for between two versions of its consent (labels of switches it asks for now and
 * didn't, and of those it doesn't ask for anymore). */
export function askedChanges(before: readonly ConsentSwitch[], after: readonly ConsentSwitch[]): { more: string[]; less: string[] } {
  const was = new Map(before.map((s) => [s.id, s.requested]));
  return {
    more: after.filter((s) => s.requested && was.get(s.id) !== true).map((s) => s.label),
    less: after.filter((s) => !s.requested && was.get(s.id) === true).map((s) => s.label),
  };
}

/** Today in this browser as a day ("2026-12-17"), for "only from today on". */
export function today(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

// --- invitations ----------------------------------------------------------------------------------------------------

const HOURS = [1, 6, 24, 72, 168, 336, 720, 2160, 4320, 8760] as const;
const plural = (n: number, one: string) => `${n.toLocaleString("en-US")} ${n === 1 ? one : `${one}s`}`;

/** "6 hours", "7 days". */
export function hoursText(hours: number): string {
  return hours < 24 || hours % 24 !== 0 ? plural(hours, "hour") : plural(hours / 24, "day");
}

/** How long an invitation may work: the usual steps up to the server's limit, with the limit and the default. */
export function invitationDurations(maxHours: number, defaultHours: number): number[] {
  return [...new Set([...HOURS.filter((h) => h <= maxHours), maxHours, Math.min(defaultHours, maxHours)])].sort((a, b) => a - b);
}

/** A link's full address on this website (the API gives the path). */
export function linkAddress(path: string, origin: string = typeof window === "undefined" ? "" : window.location.origin): string {
  return `${origin}${path}`;
}

/** "Used 1 of 5 times", "Used 2 times; no limit". */
export function usesText(uses: number | null, max: number | null): string | null {
  if (uses === null) return null;
  return max === null ? `Used ${plural(uses, "time")}; no limit` : `Used ${uses.toLocaleString("en-US")} of ${plural(max, "time")}`;
}

// --- answers in words -----------------------------------------------------------------------------------------------

/** What to say when a link or an invitation doesn't work (the server gives one answer for every reason). */
export const INVITATION_INVALID = "This invitation doesn’t work anymore. It may have run out, been used up or taken back, or it was for someone else. Ask whoever sent it for a new one.";

/** Words for refusals of joining, by the server's code (null: show the server's message). */
export function joinProblem(error: unknown): string | null {
  if (!isApiError(error)) return null;
  switch (error.code) {
    case "blend_invitation_invalid":
      return INVITATION_INVALID;
    case "blend_full":
      return error.message || "This Blend is full.";
    case "demo_restricted":
      return "Demo accounts can look around but can’t join Blends.";
    case "not_found":
      return "Nobody invited you to this Blend, or it doesn’t exist anymore.";
    default:
      return null;
  }
}
