/**
 * Sonara Insights (Phase 43), W1: how the overview's numbers (58.5) are laid out: what comes first, and in which of three
 * lists each of the others stands. Not desktop-synced; no `next/*` imports.
 */
import type { ListeningFigure } from "./types";

/** Shown large, beside the chart. */
export const LEAD = ["listened_ms", "plays", "unique_tracks", "unique_artists"] as const;

/** Listening first, then what was played and what of it was new, then habits. */
export const GROUPS: readonly { key: string; title: string; figures: readonly string[] }[] = [
  { key: "how", title: "How you listened", figures: ["starts", "completed", "partial", "skips", "completion_rate", "skip_rate", "replay_rate"] },
  { key: "what", title: "What you played", figures: ["favorite_artist", "favorite_track", "unique_albums", "unique_genres", "new_artists", "discovery_rate", "utilization"] },
  { key: "when", title: "When you listened", figures: ["average_per_day", "active_days", "most_active_day", "top_hour", "sessions", "average_session", "longest_session", "streak", "longest_streak"] },
];

export interface FigureGroup {
  key: string;
  title: string;
  figures: ListeningFigure[];
}

/** The figures in their lists. One nobody here knows goes to the end of the last list rather than missing. */
export function grouped(figures: readonly ListeningFigure[]): { lead: ListeningFigure[]; groups: FigureGroup[]; left: { labels: string[]; note: string }[] } {
  const by = new Map(figures.map((f) => [f.key, f]));
  // What can't follow a filter says so once, for all of them, instead of filling the page with "Not known".
  const silent = new Map<string, string[]>();
  for (const f of figures) if (f.value === null && f.note && figures.filter((o) => o.value === null && o.note === f.note).length > 1) silent.set(f.note, [...(silent.get(f.note) ?? []), f.label]);
  const shown = (key: string): ListeningFigure[] => {
    const f = by.get(key);
    return f && !(f.value === null && f.note && silent.has(f.note)) ? [f] : [];
  };
  const known = new Set<string>([...LEAD, ...GROUPS.flatMap((g) => g.figures)]);
  const others = figures.filter((f) => !known.has(f.key)).map((f) => f.key);
  return {
    lead: LEAD.flatMap(shown),
    groups: GROUPS.map((g, i) => ({ key: g.key, title: g.title, figures: [...g.figures, ...(i === GROUPS.length - 1 ? others : [])].flatMap(shown) })).filter((g) => g.figures.length > 0),
    left: [...silent].map(([note, labels]) => ({ note, labels })),
  };
}
