/**
 * Sonara Insights (Phase 43), W1: real answers of the server about a made-up history, trimmed, for the tests of the pages
 * about listening. Not in the app's bundle.
 */
import type { InsightsComparison } from "../types";
import type { listeningApi } from "./api";
import recorded from "./answers.json";
import type { HeatmapAnswer, HistoryAnswer, NewArtists, OverviewAnswer, RankingAnswer, SessionAnswer, SessionComparison, SessionsAnswer } from "./types";

interface Answers {
  overview: OverviewAnswer;
  ranking_artists: RankingAnswer;
  ranking_albums: RankingAnswer;
  ranking_tracks: RankingAnswer;
  ranking_genres: RankingAnswer;
  heatmap_hour_weekday: HeatmapAnswer;
  heatmap_hour: HeatmapAnswer;
  heatmap_weekday: HeatmapAnswer;
  calendar: HeatmapAnswer;
  history: HistoryAnswer;
  sessions: SessionsAnswer;
  session: SessionAnswer;
  session_comparison: SessionComparison;
  discovery: NewArtists;
  /** This month with last month. */
  compare: InsightsComparison;
  compare_three: InsightsComparison;
}

/** A copy, so a test can change it. */
export const answer = <K extends keyof Answers>(key: K): Answers[K] => structuredClone((recorded as unknown as Answers)[key]);

/** `listeningApi` with these answers. */
export const answering: Partial<{ [K in keyof typeof listeningApi]: (...args: never[]) => Promise<unknown> }> = {
  overview: async () => answer("overview"),
  ranking: async (kind: string) => answer(`ranking_${kind}` as "ranking_artists"),
  heatmap: async (kind: string) => answer(kind === "calendar" ? "calendar" : kind === "hour" ? "heatmap_hour" : kind === "weekday" ? "heatmap_weekday" : "heatmap_hour_weekday"),
  history: async () => answer("history"),
  sessions: async () => answer("sessions"),
  session: async () => answer("session"),
  compareSessions: async () => answer("session_comparison"),
  newArtists: async () => answer("discovery"),
  diversity: async () => ({ dimensions: [{ id: "genres", enough_data: true, effective: { value: 6.6 }, sentence: "As varied as 6.6 genres played equally often." }] }),
  songVersions: async () => ({ works: { total: 0, items: [] } }),
};
