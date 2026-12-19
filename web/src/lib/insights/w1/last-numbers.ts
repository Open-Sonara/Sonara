/**
 * Sonara Insights (Phase 43), W1: what Sonara shows of Insights when it's opened without a connection: the overview somebody
 * looked at last, with the artists and tracks of the same period, from what was kept in this browser (`./offline.ts`).
 * Not desktop-synced; no `next/*` imports.
 */
import { insightsKeys } from "../keys";
import { listeningKeys, type PageAsk } from "./api";
import { countedAt, type SavedAnswer } from "./offline";
import type { OverviewAnswer, RankingAnswer } from "./types";

export interface LastAnswers {
  /** When they were counted (ms). */
  at: number;
  overview: OverviewAnswer;
  artists: RankingAnswer | null;
  tracks: RankingAnswer | null;
}

const OVERVIEW = listeningKeys.overview(null).slice(0, -1);
const starts = (key: readonly unknown[], root: readonly unknown[]) => root.every((part, i) => key[i] === part);

/** `answers`: newest first. Null: no overview was opened, or Insights had nothing to show. */
export function lastAnswers(answers: readonly SavedAnswer[]): LastAnswers | null {
  if (!answers.some((a) => starts(a.key, insightsKeys.status))) return null;
  // Not one with a filter: the numbers alone wouldn't say what was left out.
  const found = answers.find((a) => starts(a.key, OVERVIEW) && (a.key[OVERVIEW.length] as PageAsk | null)?.filters == null);
  if (!found) return null;
  const overview = found.data as OverviewAnswer;
  const ask = JSON.stringify(found.key[OVERVIEW.length]);
  const ranking = (kind: string) => {
    const root = listeningKeys.ranking(kind, null).slice(0, 4);
    const same = answers.find((a) => starts(a.key, root) && JSON.stringify(a.key[4]) === ask);
    return same ? (same.data as RankingAnswer) : null;
  };
  return { at: countedAt(overview, found.at), overview, artists: ranking("artists"), tracks: ranking("tracks") };
}
