/**
 * Sonara Blend (Phase 42), W2: votes, what is left out, suggestions and notes (docs/API.md, "Voting, suggestions and
 * curating"; server `api/v1/blends_voting.py`). `/votes` answers ballots by recording `key`, without tracks: join them to
 * the playlist's items by `key` (`ballotMap`). Who voted without their name is never in an answer, and nothing here puts
 * a member id into the page.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { blendKeys } from "./keys";
import type { BlendItem, BlendPerson } from "./types";

const enc = encodeURIComponent;

export type BallotState = "none" | "open" | "approved" | "rejected" | "vetoed";
export type Reaction = "like" | "love" | "dislike" | "skip";
export type Steer = "more" | "less";
export type Aspect = "reaction" | "steer" | "veto" | "approval";
export type VoteValue = Reaction | Steer | "veto" | "approve" | "reject";

/** What the person asking said about a recording (`pending`: some of it counts with the next update). */
export interface MyVotes {
  reaction: Reaction | null;
  steer: Steer | null;
  veto: "veto" | null;
  approval: "approve" | "reject" | null;
  anonymous: boolean;
  pending: boolean;
}

export interface BallotTotals {
  likes: number;
  loves: number;
  dislikes: number;
  skips: number;
  more: number;
  less: number;
  vetoes: number;
  approvals: number;
  rejections: number;
  /** People who may vote now. */
  eligible: number;
}

/** Someone else who voted with their name and still shares it. */
export interface NamedVote {
  member_id: UUID;
  name: string;
  color: number | null;
  reaction: Reaction | null;
  steer: Steer | null;
  veto: "veto" | null;
  approval: "approve" | "reject" | null;
}

/** How a recording stands for the person asking. */
export interface Ballot {
  key: string;
  state: BallotState;
  /** The Blend's rule is about this recording. */
  votable: boolean;
  closes_at: ISODateTime | null;
  totals: BallotTotals;
  you: MyVotes;
  named: NamedVote[];
}

/** The Blend's voting rule for the buttons of the person asking. */
export interface VoteRule {
  enabled: boolean;
  rule: string;
  applies_to: "suggestions" | "discoveries" | "everything";
  open_days: number;
  eligible: number;
  /** Votes that decide (0: no rule). */
  needed: number;
  can_react: boolean;
  can_veto: boolean;
  can_approve: boolean;
  anonymous: { allowed: boolean; always: boolean; note: string | null };
}

export interface VotesAnswer {
  rule: VoteRule;
  items: Ballot[];
  hidden: number;
}

export interface FeedbackBody {
  recording_key: string;
  aspect: Aspect;
  value: VoteValue | null;
  anonymous?: boolean;
  apply_globally?: boolean;
}

export type FeedbackAnswer = Ballot & { applied_globally: "favorite" | "hidden" | "discover" | null };

export type ExclusionKind = "recording" | "work" | "artist" | "genre" | "language" | "version_type" | "explicit";

export interface Exclusion {
  id: UUID;
  kind: ExclusionKind;
  kind_label: string;
  for: "blend" | "me";
  ref: string | null;
  label: string;
  /** The last day it counts (a date in the Blend's time zone); null: always. */
  until: string | null;
  /** Your own, waiting for the next update. */
  pending: boolean;
  created_at: ISODateTime;
}

export interface ExclusionsAnswer {
  items: Exclusion[];
  hidden: number;
  can_configure: boolean;
}

export interface ExclusionBody {
  kind: ExclusionKind;
  ref?: string | null;
  for?: "me" | "blend";
  until?: string | null;
}

/** Someone beside something ("A participant" without id and color; null when nobody may be mentioned). */
export type By = BlendPerson | null;

export type SuggestionStatus = "pending" | "approved" | "rejected" | "withdrawn" | "expired";

export interface Suggestion {
  id: UUID;
  kind: "track" | "version";
  status: SuggestionStatus;
  item: BlendItem;
  replaces: BlendItem | null;
  note: string | null;
  by: By;
  created_at: ISODateTime;
  closes_at: ISODateTime | null;
  decided_at: ISODateTime | null;
  /** Only for approved ones: a rejection never says who. */
  decided_by: By;
  /** It was decided by the votes (approved or rejected without anyone deciding); false while it's open. */
  by_vote: boolean;
  votes: Ballot;
  can_decide: boolean;
  can_withdraw: boolean;
}

export interface SuggestionsAnswer {
  items: Suggestion[];
  hidden: number;
  /** Suggestions are voted on here. */
  by_vote: boolean;
  next_cursor: string | null;
}

export interface SuggestionBody {
  recording_key: string;
  replaces_key?: string | null;
  note?: string | null;
  hide_name?: boolean;
}

export interface Note {
  text: string;
  by: By;
  yours: boolean;
  created_at: ISODateTime;
}

export interface NotesAnswer {
  items: { key: string; notes: Note[] }[];
}

const base = (id: UUID) => `/blends/${enc(id)}`;

export const votesApi = {
  /** The rule and how recordings stand (without `keys`: the playlist's). */
  votes: (id: UUID, keys?: readonly string[]) => api.get<VotesAnswer>(`${base(id)}/votes`, { query: { keys: keys && keys.length > 0 ? [...keys] : undefined } }),
  feedback: (id: UUID, body: FeedbackBody) => api.post<FeedbackAnswer>(`${base(id)}/feedback`, body),
  exclusions: (id: UUID) => api.get<ExclusionsAnswer>(`${base(id)}/exclusions`),
  exclude: (id: UUID, body: ExclusionBody) => api.post<Exclusion>(`${base(id)}/exclusions`, body),
  removeExclusion: (id: UUID, exclusionId: UUID) => api.delete<void>(`${base(id)}/exclusions/${enc(exclusionId)}`),
  suggestions: (id: UUID, status: "open" | "decided" | "all" = "open", cursor?: string | null) =>
    api.get<SuggestionsAnswer>(`${base(id)}/suggestions`, { query: { status, cursor: cursor ?? undefined } }),
  suggest: (id: UUID, body: SuggestionBody) => api.post<Suggestion>(`${base(id)}/suggestions`, body),
  approve: (id: UUID, suggestionId: UUID, anonymous = false) => api.post<Suggestion>(`${base(id)}/suggestions/${enc(suggestionId)}/approve`, { anonymous }),
  reject: (id: UUID, suggestionId: UUID, anonymous = false) => api.post<Suggestion>(`${base(id)}/suggestions/${enc(suggestionId)}/reject`, { anonymous }),
  withdraw: (id: UUID, suggestionId: UUID) => api.post<Suggestion>(`${base(id)}/suggestions/${enc(suggestionId)}/withdraw`),
  notes: (id: UUID, keys?: readonly string[]) => api.get<NotesAnswer>(`${base(id)}/notes`, { query: { keys: keys && keys.length > 0 ? [...keys] : undefined } }),
  writeNote: (id: UUID, key: string, text: string) => api.put<NotesAnswer>(`${base(id)}/notes/${enc(key)}`, { text }),
  deleteNote: (id: UUID, key: string) => api.delete<void>(`${base(id)}/notes/${enc(key)}`),
};

/** Query keys, under the root that `blend.feedback.updated`, `blend.track.suggested` and `blend.track.approved` refresh. */
export const voteKeys = {
  playlist: (id: UUID) => [...blendKeys.votes(id), "playlist"] as const,
  some: (id: UUID, keys: readonly string[]) => [...blendKeys.votes(id), "keys", ...keys] as const,
  exclusions: (id: UUID) => [...blendKeys.votes(id), "exclusions"] as const,
  suggestions: (id: UUID, status: string) => [...blendKeys.votes(id), "suggestions", status] as const,
  notes: (id: UUID) => [...blendKeys.votes(id), "notes"] as const,
};

/** Ballots by recording key. */
export function ballotMap(answer: VotesAnswer | undefined | null): Map<string, Ballot> {
  return new Map((answer?.items ?? []).map((b) => [b.key, b]));
}

/** Notes by recording key. */
export function notesMap(answer: NotesAnswer | undefined | null): Map<string, Note[]> {
  return new Map((answer?.items ?? []).map((n) => [n.key, n.notes]));
}

const count = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;

/** "2 likes, 1 dislike" from the totals (loves count as likes here, as the API's discovery totals do); empty for none. */
export function totalsText(totals: BallotTotals): string {
  const parts: string[] = [];
  if (totals.loves > 0) parts.push(count(totals.loves, "love"));
  if (totals.likes > 0) parts.push(count(totals.likes, "like"));
  if (totals.dislikes > 0) parts.push(count(totals.dislikes, "dislike"));
  if (totals.skips > 0) parts.push(count(totals.skips, "skip"));
  if (totals.more > 0) parts.push(`${count(totals.more, "ask", "ask")} for more like it`);
  if (totals.less > 0) parts.push(`${count(totals.less, "ask", "ask")} for less like it`);
  if (totals.vetoes > 0) parts.push(count(totals.vetoes, "veto", "vetoes"));
  if (totals.approvals > 0) parts.push(count(totals.approvals, "approval"));
  if (totals.rejections > 0) parts.push(count(totals.rejections, "vote against", "votes against"));
  return parts.join(", ");
}

/** The words for a ballot's state (null for "none"). */
export function stateText(state: BallotState): string | null {
  switch (state) {
    case "open":
      return "Voting is open";
    case "approved":
      return "Approved";
    case "rejected":
      return "Turned down";
    case "vetoed":
      return "Vetoed: it’s left out of this Blend";
    default:
      return null;
  }
}

/**
 * How many more votes decide an open ballot, in words ("2 more approvals are needed"), or null. Counts only votes that
 * already count (never who cast a vote without their name).
 */
export function neededText(ballot: Ballot, rule: VoteRule): string | null {
  if (!rule.enabled || rule.needed <= 0 || !ballot.votable) return null;
  if (rule.rule === "majority" || rule.rule === "unanimous" || rule.rule === "host") {
    if (ballot.state !== "open") return null;
    if (rule.rule === "host") return "The host decides.";
    const left = Math.max(0, rule.needed - ballot.totals.approvals);
    return left > 0 ? `${count(left, "more approval")} ${left === 1 ? "is" : "are"} needed.` : null;
  }
  if (rule.rule === "threshold") {
    if (ballot.state === "vetoed") return null;
    const against = ballot.totals.vetoes + ballot.totals.dislikes;
    const left = Math.max(0, rule.needed - against);
    return left > 0 && against > 0 ? `${count(left, "more vote")} against would take it out.` : null;
  }
  return null;
}

/** What `applied_globally` did, for a toast (null: nothing). */
export function appliedText(applied: FeedbackAnswer["applied_globally"]): string | null {
  switch (applied) {
    case "favorite":
      return "It’s in your favorites too.";
    case "hidden":
      return "It’s hidden from your own recommendations too.";
    case "discover":
      return "Discover will use this for your own recommendations too.";
    default:
      return null;
  }
}

/** The labels of reactions and steering, for buttons and menus. */
export const REACTIONS: readonly { value: Reaction; label: string }[] = [
  { value: "like", label: "Like" },
  { value: "love", label: "Love" },
  { value: "dislike", label: "Dislike" },
  { value: "skip", label: "Skip" },
];

export const STEERS: readonly { value: Steer; label: string }[] = [
  { value: "more", label: "More like this" },
  { value: "less", label: "Less like this" },
];

/** Whether voting without one's name can be chosen (false also when the person's votes never carry their name). */
export function canChooseAnonymous(rule: VoteRule): boolean {
  return rule.anonymous.allowed && !rule.anonymous.always;
}

/** The ballot for a key, or one where nothing was said yet. */
export function ballotOf(ballots: Map<string, Ballot>, key: string): Ballot | null {
  return ballots.get(key) ?? null;
}

/** A date (`YYYY-MM-DD`) as people read it, without shifting it by the time zone. */
export function dayText(day: string): string {
  const [y, m, d] = day.split("-").map(Number);
  if (!y || !m || !d) return day;
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });
}

/** "Until Mar 3, 2027" or "Always". */
export function untilText(until: string | null): string {
  return until ? `Until ${dayText(until)}` : "Always";
}

/** A suggestion's status in words. Under majority or unanimity a suggestion nobody else approved in time is turned down;
 * one the suggester couldn't decide on themselves (the host decides) runs out. */
export function suggestionStatusText(status: SuggestionStatus): string {
  switch (status) {
    case "pending":
      return "Open";
    case "approved":
      return "Approved";
    case "rejected":
      return "Turned down";
    case "withdrawn":
      return "Withdrawn";
    case "expired":
      return "Nobody decided in time";
  }
}

/** What the Blend's rule is about (`settings.voting.applies_to`; the options have no words for it). */
export const APPLIES_TO_TEXT: Record<VoteRule["applies_to"], string> = {
  suggestions: "It decides about what people suggest.",
  discoveries: "It decides about what people suggest and about discoveries.",
  everything: "It decides about every track of the playlist.",
};

/** The kinds that can be left out from the Votes page (tracks and songs are left out from their rows). */
export const EXCLUDE_KINDS: readonly { value: Exclude<ExclusionKind, "recording" | "work">; label: string }[] = [
  { value: "artist", label: "An artist" },
  { value: "genre", label: "A genre, with its subgenres" },
  { value: "language", label: "A language" },
  { value: "version_type", label: "A kind of version" },
  { value: "explicit", label: "Explicit music" },
];
