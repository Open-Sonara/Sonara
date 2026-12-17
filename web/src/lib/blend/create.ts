/**
 * Sonara Blend (Phase 42), W1: starting a Blend (`/blends/new`, `POST /blends`). The steps are type → people → rules →
 * what I share → review; the draft lives in the page, so going back and forth or a refused step loses nothing. Creating is
 * joining: the request always carries every switch, as the person left them (`choices`). People chosen in the people step
 * are invited once the Blend exists (`POST /blends/{id}/invitations`), and a link is made when asked for.
 * Not desktop-synced; no `next/*` imports.
 */
import type { InvitablePerson } from "./people";
import { completeChoices, startingSharing } from "./people";
import { applyChanges, objectChanges, settingsProblems } from "./rules";
import type { BlendChoices, BlendCreate, BlendOptions, BlendPreferences, BlendRole, BlendSettings } from "./types";

export const CREATE_STEPS = [
  { key: "type", label: "Type" },
  { key: "people", label: "People" },
  { key: "rules", label: "Rules" },
  { key: "share", label: "What you share" },
  { key: "review", label: "Review" },
] as const;
export type CreateStep = (typeof CREATE_STEPS)[number]["key"];

export interface InviteChoice {
  person: InvitablePerson;
  role: BlendRole;
}

export interface CreateDraft {
  type: string;
  name: string;
  description: string;
  /** A `datetime-local` value ("2027-01-31T18:00"), "" for none. */
  ends: string;
  timezone: string;
  allow_guests: boolean;
  settings: BlendSettings;
  people: InviteChoice[];
  message: string;
  link: { make: boolean; role: BlendRole; hours: number; max_uses: number | null };
  choices: BlendChoices;
}

type TypeOption = BlendOptions["types"][number];

function typeOf(options: BlendOptions, id: string): TypeOption {
  const found = options.types.find((t) => t.id === id) ?? options.types[0];
  if (!found) throw new Error("The server lists no Blend types.");
  return found;
}

/** What the form starts with: the first type (or `type`), its defaults, and my switches as joining would start them:
 * the ones the Blend asks for that are also on in my own preferences. */
export function newDraft(options: BlendOptions, preferences: BlendPreferences | null, type?: string): CreateDraft {
  const kind = typeOf(options, type ?? "group");
  const ids = options.switches.map((s) => s.id);
  const own = preferences?.sharing ?? Object.fromEntries(options.switches.map((s) => [s.id, s.default]));
  const settings = structuredClone(kind.defaults);
  return {
    type: kind.id,
    name: "",
    description: "",
    ends: "",
    timezone: options.timezone,
    allow_guests: false,
    settings,
    people: [],
    message: "",
    link: { make: false, role: "participant", hours: Math.min(168, options.limits.invitation_max_days * 24), max_uses: 1 },
    choices: completeChoices(ids, { sharing: startingSharing(ids, settings.sharing_request, own), anonymous: false }),
  };
}

/** Another type: its defaults, with what the person changed in the rules kept. */
export function withType(draft: CreateDraft, options: BlendOptions, type: string): CreateDraft {
  const before = typeOf(options, draft.type).defaults;
  const next = typeOf(options, type);
  const changed = objectChanges(before, draft.settings);
  const settings = applyChanges(next.defaults, changed);
  const people = next.max_participants !== null ? draft.people.slice(0, Math.max(0, next.max_participants - 1)) : draft.people;
  return { ...draft, type: next.id, settings, people };
}

/** A `datetime-local` value as an ISO time (null: empty or not a time). */
export function localToIso(value: string): string | null {
  if (!value) return null;
  const time = new Date(value);
  return Number.isNaN(time.getTime()) ? null : time.toISOString();
}

/** An ISO time as a `datetime-local` value in this browser's time zone. */
export function isoToLocal(iso: string | null): string {
  if (!iso) return "";
  const t = new Date(iso);
  if (Number.isNaN(t.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${t.getFullYear()}-${pad(t.getMonth() + 1)}-${pad(t.getDate())}T${pad(t.getHours())}:${pad(t.getMinutes())}`;
}

/** `POST /blends`: settings only where they differ from the type's defaults, every switch. */
export function createBody(draft: CreateDraft, options: BlendOptions): BlendCreate {
  const settings = objectChanges(typeOf(options, draft.type).defaults, draft.settings);
  const ids = options.switches.map((s) => s.id);
  return {
    name: draft.name.trim(),
    type: draft.type,
    description: draft.description.trim(),
    timezone: draft.timezone,
    expires_at: localToIso(draft.ends),
    allow_guests: draft.allow_guests,
    settings,
    choices: completeChoices(ids, draft.choices),
  };
}

/** The step where a field the server refused is edited. */
export function stepOf(field: string): CreateStep {
  const head = field.split(".")[0];
  if (["name", "description", "type", "expires_at", "timezone"].includes(head)) return "type";
  if (head === "choices") return "share";
  return "rules";
}

/** What can be checked before asking the server, by step. */
export function draftProblems(draft: CreateDraft, options: BlendOptions, now: Date = new Date()): Partial<Record<CreateStep, Record<string, string>>> {
  const out: Partial<Record<CreateStep, Record<string, string>>> = {};
  const say = (step: CreateStep, field: string, message: string) => {
    out[step] = { ...out[step], [field]: message };
  };
  if (!draft.name.trim()) say("type", "name", "Give the Blend a name.");
  if (draft.name.trim().length > 200) say("type", "name", "Use at most 200 characters.");
  const ends = localToIso(draft.ends);
  if (draft.type === "temporary" && !ends) say("type", "expires_at", "Choose when this Blend ends.");
  if (draft.ends && !ends) say("type", "expires_at", "Enter a date and time.");
  if (ends && new Date(ends) <= now) say("type", "expires_at", "Choose an end in the future.");
  for (const [field, message] of Object.entries(settingsProblems(draft.settings, options.limits))) say("rules", field, message);
  if (draft.type === "genre" && draft.settings.rules.content.genres.include.length === 0) say("rules", "settings.rules.content.genres.include", "Choose at least one genre for a Genre Blend.");
  const max = typeOf(options, draft.type).max_participants;
  if (max !== null && draft.people.length > max - 1) say("people", "people", `A ${typeOf(options, draft.type).label} Blend is for ${max} people: invite ${max - 1 === 1 ? "one person" : `${max - 1} people`}.`);
  return out;
}

/** "Invite at least 2 more people" for types that want more than who was chosen (null: enough). */
export function peopleHint(draft: CreateDraft, options: BlendOptions): string | null {
  const kind = typeOf(options, draft.type);
  const coming = 1 + draft.people.length + (draft.link.make ? 1 : 0);
  if (coming >= kind.min_participants) return null;
  const missing = kind.min_participants - 1 - draft.people.length;
  return `A ${kind.label} Blend works best with ${kind.min_participants} people or more. You can start it now and invite ${missing === 1 ? "one more person" : `${missing} more people`} later.`;
}

/** What a type sets, in words, compared with a Group Blend (the usual one). */
export function typeSummary(options: BlendOptions, id: string): string[] {
  const kind = typeOf(options, id);
  const base = typeOf(options, "group").defaults;
  const d = kind.defaults;
  const label = (list: { id: string; label: string }[], code: string) => list.find((l) => l.id === code)?.label ?? code;
  const out: string[] = [];
  if (kind.max_participants !== null) out.push(`For ${kind.max_participants} people`);
  else if (kind.min_participants > 2) out.push(`For ${kind.min_participants} people or more`);
  if (d.mode !== base.mode) out.push(`Mode: ${label(options.modes, d.mode)}`);
  if (d.refresh.cadence !== base.refresh.cadence) out.push(`New playlist: ${label(options.cadences, d.refresh.cadence).toLowerCase()}`);
  if (d.rules.content.explicit === "clean_only") out.push("Clean music only");
  if (d.rules.length.value !== base.rules.length.value || d.rules.length.unit !== base.rules.length.unit) out.push(`${d.rules.length.value} ${d.rules.length.unit}`);
  if (d.rules.sound.energy_min !== null || d.rules.sound.danceability_min !== null) out.push("Energetic, danceable music");
  if (d.rules.external_discoveries && !base.rules.external_discoveries) out.push("Also music from outside the library");
  if (d.voting.rule !== base.voting.rule) out.push(`Votes: ${label(options.veto_rules, d.voting.rule).toLowerCase()}`);
  if (id === "temporary") out.push("Needs an end date");
  if (id === "genre") out.push("You pick the genres");
  return out;
}
