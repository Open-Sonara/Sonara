/**
 * Sonara Blend (Phase 42), W3: challenges and games (`/blends/{id}/challenges`). Quizzes use Rewind's question shape
 * without its high scores or time bonus; goals count what all of you do. Questions about a person need their switches
 * and disappear when they withdraw. Challenges never change how anything plays.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { ISODateTime, QuizClip, QuizDifficulty, UUID } from "@/lib/api/types";
import { LISTENS_ALONG } from "./actions";
import { blendKeys } from "./keys";
import type { BlendItem, BlendJob, BlendParticipant, BlendPerson } from "./types";

export interface ChallengeKind {
  id: string;
  label: string;
  description: string;
  quiz: boolean;
}

export interface ChallengeGoal {
  target: number;
  progress: number | null;
  reached: boolean;
  genre: { id: string; name: string } | null;
  person: BlendPerson | null;
}

export interface ChallengeMine {
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
  correct: number | null;
  answered: number | null;
  score: number | null;
  next_question: number | null;
  progress: number | null;
}

export interface ChallengeResult {
  person: BlendPerson;
  finished: boolean;
  correct: number | null;
  answered: number | null;
  progress: number | null;
}

export interface Challenge {
  id: UUID;
  kind: string;
  label: string;
  description: string;
  quiz: boolean;
  status: "open" | "closed";
  created_at: ISODateTime;
  closes_at: ISODateTime | null;
  created_by: BlendPerson | null;
  can_manage: boolean;
  /** How many questions there are (quizzes; null for goals). */
  questions: number | null;
  difficulty: QuizDifficulty | null;
  goal: ChallengeGoal | null;
  /** How far you are (null: you haven't started it). */
  mine: ChallengeMine | null;
  /** People who took part and may be named, the best first. */
  results: ChallengeResult[];
  /** `GET` of one: the tracks of a goal (null for quizzes). */
  tracks?: { items: BlendItem[]; hidden: number } | null;
}

export interface ChallengeList {
  items: Challenge[];
  next_cursor: string | null;
  kinds: ChallengeKind[];
  /** Whether the Blend uses an extension that writes questions (servers from integration part 1 on). */
  modules?: boolean;
}

export interface ChallengeQuestion {
  index: number;
  type: string;
  prompt: string;
  media: { clip?: QuizClip; cover?: { url: string } };
  choices: { label: string }[];
  /** The extension that wrote it (null: Sonara's own question). */
  source?: { module_id: string; module_name: string | null } | null;
  /** For a question you answered. */
  result: { choice: number; correct: boolean; correct_choice: number; explanation: string | null } | null;
}

export interface ChallengeAnswer {
  correct: boolean;
  correct_choice: number;
  explanation: string | null;
  points: number;
  score: number;
  streak: number;
  next_question: number | null;
  finished: boolean;
}

export interface NewChallenge {
  kind: string;
  count?: number;
  difficulty?: QuizDifficulty;
  target?: number;
  member_id?: string;
  genre_id?: string;
  days?: number;
  modules?: boolean;
}

/** A challenge is made at once (201), or by a job when extensions write questions (202 `{ job }`). */
export type CreatedChallenge = { challenge: Challenge; job: null } | { challenge: null; job: BlendJob };

export const challengeKeys = {
  list: (id: UUID, status: string) => [...blendKeys.history(id), "challenges", status] as const,
  one: (id: UUID, challengeId: UUID) => [...blendKeys.history(id), "challenge", challengeId] as const,
  question: (id: UUID, challengeId: UUID, index: number) => [...blendKeys.history(id), "challenge", challengeId, "question", index] as const,
  /** Who is in the Blend, for "whose favorite genre" (only named people are offered). */
  people: (id: UUID) => [...blendKeys.members(id), "challenge-people"] as const,
};

const base = (id: UUID) => `/blends/${id}/challenges`;

export const challengesApi = {
  list: (id: UUID, status?: "open" | "closed", cursor?: string | null, limit = 20) =>
    api.get<ChallengeList>(base(id), { query: { status, cursor: cursor ?? undefined, limit } }),
  get: (id: UUID, challengeId: UUID) => api.get<Challenge>(`${base(id)}/${challengeId}`),
  create: async (id: UUID, body: NewChallenge): Promise<CreatedChallenge> => {
    const answer = await api.post<Challenge | { job: BlendJob }>(base(id), body);
    if (answer && "job" in answer && answer.job) return { challenge: null, job: answer.job };
    return { challenge: answer as Challenge, job: null };
  },
  start: (id: UUID, challengeId: UUID) => api.post<Challenge>(`${base(id)}/${challengeId}/start`),
  question: (id: UUID, challengeId: UUID, index: number) => api.get<ChallengeQuestion>(`${base(id)}/${challengeId}/questions/${index}`),
  answer: (id: UUID, challengeId: UUID, question: number, choice: number) => api.post<ChallengeAnswer>(`${base(id)}/${challengeId}/answers`, { question, choice }),
  close: (id: UUID, challengeId: UUID) => api.post<Challenge>(`${base(id)}/${challengeId}/close`),
  remove: (id: UUID, challengeId: UUID) => api.delete<void>(`${base(id)}/${challengeId}`),
  people: (id: UUID) => api.get<{ items: BlendParticipant[] }>(`/blends/${id}/members`),
};

/** The people whose favorite genre a challenge can be about: named participants other than you (never anyone anonymous). */
export function genrePeople(items: readonly BlendParticipant[]): { member_id: string; name: string }[] {
  return items.filter((p) => !p.you && !p.anonymous && p.kind === "user" && p.role !== "viewer" && p.member_id).map((p) => ({ member_id: p.member_id, name: p.name }));
}

/** How long a clip is at each difficulty (Rewind's clips); the questions are the same. */
export const CHALLENGE_DIFFICULTIES: { value: QuizDifficulty; label: string; description: string }[] = [
  { value: "easy", label: "Easy", description: "15-second clips." },
  { value: "normal", label: "Normal", description: "10-second clips." },
  { value: "hard", label: "Hard", description: "5-second clips." },
  { value: "expert", label: "Expert", description: "3-second clips." },
];

/** Kinds that are goals for everyone rather than quizzes (`GOALS` on the server). */
export const GOAL_KINDS = new Set(["like_together", "explore_genre"]);

/** Why a kind can't be started now, when the website knows it before asking (the server says why otherwise). */
export function kindBlocked(
  kind: string,
  blend: { status: string; access: { vote: boolean; take_part: boolean }; settings: { voting: { enabled: boolean } } },
  modules = false,
): string | null {
  if (blend.status === "archived") return "This Blend is archived, so nothing new can be started.";
  if (blend.status === "expired") return "This Blend has ended, so nothing new can be started.";
  if (!blend.access.take_part) return LISTENS_ALONG;
  if (kind === "like_together" && !blend.settings.voting.enabled) return "This needs likes, and voting is turned off in this Blend.";
  if (kind === "module" && !modules) return "This Blend uses no extension that writes questions.";
  return null;
}

/** What the finished job that made a challenge says: the new challenge and anything that didn't go as asked. */
export function madeChallenge(result: Record<string, unknown>): { id: string | null; warnings: string[] } {
  const id = typeof result.challenge_id === "string" ? result.challenge_id : null;
  const warnings = Array.isArray(result.warnings)
    ? result.warnings.flatMap((w) => (w && typeof w === "object" && typeof (w as { message?: unknown }).message === "string" ? [(w as { message: string }).message] : []))
    : [];
  return { id, warnings };
}

/** The reason a kind was refused, from a 422 (`fields.kind`) or a 409. */
export function refusalText(error: unknown): string | null {
  if (!isApiError(error)) return null;
  const field = error.fields?.kind?.[0] ?? error.fields?.member_id?.[0] ?? error.fields?.genre_id?.[0];
  if (field) return field;
  if (error.status === 409 || error.status === 403 || error.status === 422) return error.message;
  return null;
}

/** "3 of 5 right". */
export function rightText(correct: number | null, answered: number | null): string | null {
  if (correct === null || answered === null || answered === 0) return null;
  return `${correct.toLocaleString("en-US")} of ${answered.toLocaleString("en-US")} right`;
}

/** "4 of 10 tracks" for a goal. */
export function goalText(goal: ChallengeGoal, kind: string): string {
  const unit = kind === "explore_genre" ? "plays" : "tracks";
  const progress = goal.progress === null ? null : Math.min(goal.progress, goal.target);
  if (progress === null) return `Goal: ${goal.target.toLocaleString("en-US")} ${unit}`;
  return `${progress.toLocaleString("en-US")} of ${goal.target.toLocaleString("en-US")} ${unit}`;
}

/** What a goal asks of everyone, in a sentence. */
export function goalDescription(goal: ChallengeGoal, kind: string): string {
  if (kind === "explore_genre" && goal.genre) {
    const whose = goal.person ? (goal.person.you ? "your" : `${goal.person.name}’s`) : "a participant’s";
    return `Play ${goal.target.toLocaleString("en-US")} tracks of ${goal.genre.name}, one of ${whose} favorite genres.`;
  }
  if (kind === "like_together") return `Find ${goal.target.toLocaleString("en-US")} tracks that everyone in the Blend likes.`;
  return "";
}

/** How far a challenge is, in words: a goal's progress (yours for a genre to explore), your answers, or its size. */
export function challengeProgress(c: Pick<Challenge, "kind" | "goal" | "mine" | "questions">): string | null {
  if (c.goal) return goalText(c.kind === "explore_genre" && c.mine ? { ...c.goal, progress: c.mine.progress } : c.goal, c.kind);
  if (c.mine) return rightText(c.mine.correct, c.mine.answered) ?? (c.mine.finished_at ? "Finished" : "Started");
  return c.questions !== null ? `${c.questions} ${c.questions === 1 ? "question" : "questions"}` : null;
}

/** Where you are in a challenge: what the main button says. */
export function nextStep(challenge: Pick<Challenge, "status" | "quiz" | "mine" | "questions">): "start" | "continue" | "results" | "closed" {
  if (challenge.mine === null) return challenge.status === "open" ? "start" : "closed";
  if (challenge.quiz) {
    if (challenge.mine.finished_at || challenge.mine.next_question === null) return "results";
    return challenge.status === "open" ? "continue" : "results";
  }
  return challenge.status === "open" && !challenge.mine.finished_at ? "continue" : "results";
}

/** "Closes Mar 3" / "Open until someone closes it" / "Closed". */
export function closesText(challenge: Pick<Challenge, "status" | "closes_at">, now: Date = new Date()): string {
  if (challenge.status === "closed") return "Closed";
  if (!challenge.closes_at) return "Open until someone closes it";
  const at = new Date(challenge.closes_at);
  const sameYear = at.getFullYear() === now.getFullYear();
  return `Open until ${at.toLocaleDateString("en-US", { month: "short", day: "numeric", year: sameYear ? undefined : "numeric" })}`;
}
