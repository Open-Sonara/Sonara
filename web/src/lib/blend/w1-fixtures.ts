/**
 * Sonara Blend (Phase 42), W1: answers for W1's unit tests (only tests import this): the options, an offer to join, the
 * people of a Blend, one's privacy.
 */
import { BLEND_ID, blendSettings } from "./fixtures";
import type { BlendMember, BlendOffer, BlendPrivacy, ConsentSwitch } from "./people";
import type { BlendOptions } from "./types";

const word = (id: string, label: string, description = "") => ({ id, label, description });

export const SWITCH_IDS = Object.keys(blendSettings.sharing_request);

export function blendOptions(over: Partial<BlendOptions> = {}): BlendOptions {
  return {
    types: [
      { ...word("group", "Group", "For three or more people."), min_participants: 3, max_participants: null, defaults: blendSettings },
      { ...word("duo", "Duo", "For two people."), min_participants: 2, max_participants: 2, defaults: blendSettings },
      { ...word("temporary", "Temporary", "Ends on a date you set."), min_participants: 2, max_participants: null, defaults: blendSettings },
    ],
    statuses: [word("active", "Active"), word("paused", "Paused"), word("archived", "Archived"), word("expired", "Ended")],
    modes: [word("balanced", "Balanced"), word("discovery", "Discovery"), word("custom", "Custom")],
    weightings: [word("equal", "Equal"), word("custom", "Custom")],
    pools: [word("shared_favorites", "Shared favorites")],
    availability: [word("everyone", "Everyone can play it")],
    orders: [word("smooth", "Smooth")],
    cadences: [word("manual", "Only when asked"), word("weekly", "Every week"), word("daily", "Every day"), word("monthly", "Every month")],
    veto_rules: [word("none", "No vetoes"), word("threshold", "Enough negative votes")],
    roles: [word("owner", "Owner"), word("administrator", "Administrator"), word("curator", "Curator"), word("participant", "Participant"), word("viewer", "Viewer"), word("guest", "Guest")],
    needs: [
      { id: "vote", label: "Vote" },
      { id: "invite", label: "Invite people" },
      { id: "configure", label: "Change the Blend's settings" },
    ],
    switches: SWITCH_IDS.map((id) => ({ ...word(id, `Switch ${id}`, `What ${id} shares.`), default: id !== "modules" && id !== "private_sessions" })),
    compatibility_categories: [],
    notification_kinds: [
      { ...word("invitation", "Invitations"), default: true },
      { ...word("member_joined", "New participants"), default: false },
    ],
    triggers: [
      { id: "join", label: "Someone joined" },
      { id: "rules", label: "Settings changed" },
    ],
    job_kinds: [],
    colors: 12,
    limits: {
      max_participants: 12,
      max_tracks: 500,
      max_blends_per_person: 20,
      manual_cooldown_minutes: 10,
      min_interval_hours: 6,
      allow_links: true,
      invitation_max_days: 14,
      guests_enabled: false,
      guests_per_blend: 5,
      guest_max_days: 7,
      external_discovery: false,
      advanced_analysis: true,
    },
    timezone: "UTC",
    can_create: true,
    ...over,
  };
}

export function consentSwitches(requested: Record<string, boolean> = blendSettings.sharing_request, suggested: Record<string, boolean> = {}): ConsentSwitch[] {
  return SWITCH_IDS.map((id) => ({ id, label: `Switch ${id}`, description: `What ${id} shares.`, requested: requested[id] === true, suggested: suggested[id] === true }));
}

export function blendOffer(over: Partial<BlendOffer> = {}): BlendOffer {
  const suggested = Object.fromEntries(SWITCH_IDS.map((id) => [id, ["artists", "tracks", "genres", "statistics"].includes(id)]));
  return {
    member: false,
    invitation: { id: "1a000000-0000-4000-8000-000000000001", link: false, role: "participant", message: "Join us", from: { member_id: "m-owner", name: "Ada", color: 2, you: false }, expires_at: "2026-12-31T10:00:00Z" },
    blend: {
      id: BLEND_ID,
      name: "Road trip",
      description: "For the drive",
      type: "group",
      status: "active",
      artwork_url: null,
      expires_at: null,
      participants: 2,
      guests: 0,
      viewers: 0,
      people: ["Ada"],
      capacity: 12,
      full: false,
      rules: { mode: "balanced", weighting: "equal", length: { unit: "tracks", value: 50 }, familiarity: 70, availability: "everyone", explicit: "any", external_discoveries: false, extensions: 0, cadence: "weekly", voting: { enabled: true, rule: "none", applies_to: "suggestions" } },
    },
    consent: {
      consent_version: 3,
      switches: consentSwitches(blendSettings.sharing_request, suggested),
      suggested: { sharing: suggested, anonymous: false, history_from: null },
      anonymity: { offered: true, message: "Your name isn't shown anywhere. In a small group the others can still guess." },
      notes: [{ code: "private_plays_unknown", message: "Plays from private sessions before 1.14 can't be told apart." }],
      preview: { status: "ready", message: "This is what the Blend gets.", artists: [{ id: "a1", name: "Nina Simone" }], statistics: { plays: 10, plays_last_year: 5, likes: 2 } },
    },
    ...over,
  };
}

export function blendMember(over: Partial<BlendMember> = {}): BlendMember {
  return {
    member_id: "b1e4d000-0000-4000-8000-0000000000b2",
    name: "Ben",
    color: 1,
    you: false,
    anonymous: false,
    kind: "user",
    role: "participant",
    joined_at: "2026-12-02T10:00:00Z",
    weight: null,
    away: false,
    can: { roles: ["administrator", "curator", "participant", "viewer"], weight: true, remove: true, take_over: true },
    ...over,
  };
}

export function blendPrivacy(over: Partial<BlendPrivacy> = {}): BlendPrivacy {
  const sharing = Object.fromEntries(SWITCH_IDS.map((id) => [id, ["artists", "tracks", "genres", "attribution"].includes(id)]));
  const offer = blendOffer();
  return {
    member_id: "b1e4d000-0000-4000-8000-0000000000a1",
    role: "participant",
    sharing,
    anonymous: false,
    history_from: null,
    in_use: true,
    consented_at: "2026-12-02T10:00:00Z",
    consent_outdated: false,
    consent: { ...offer.consent, suggested: { sharing, anonymous: false, history_from: null }, switches: consentSwitches(blendSettings.sharing_request, sharing) },
    records: [{ version: 3, sharing, anonymous: false, history_from: null, given_at: "2026-12-02T10:00:00Z", withdrawn_at: null }],
    ...over,
  };
}
