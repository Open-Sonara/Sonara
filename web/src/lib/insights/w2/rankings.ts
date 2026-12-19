/**
 * Sonara Insights (Phase 43), W2: the rankings (`GET /insights/rankings/{kind}`): which lists are on which page, how their
 * orders are said, and an answer as rows. Not desktop-synced; no `next/*` imports.
 */
import { countUnit, formatValue } from "../chart";
import type { FilterNode, InsightsResult, ResultValue } from "../types";
import type { Ranking } from "./types";
import { inText, listed, numberOf, UNKNOWN } from "./words";

export type RankingsPageKey = "tracks" | "artists" | "albums" | "genres";

interface PageOfRankings {
  title: string;
  description: string;
  /** The lists it has, by the name the server gives them; the first is the page's own. */
  kinds: readonly string[];
}

export const RANKING_PAGES: Record<RankingsPageKey, PageOfRankings> = {
  tracks: { title: "Tracks", description: "What you play most, as single recordings or with all versions of a song together.", kinds: ["tracks", "works", "versions"] },
  artists: { title: "Artists", description: "Who you play most, and who is behind the music.", kinds: ["artists", "featured_artists", "producers", "remixers", "composers", "songwriters"] },
  albums: { title: "Albums", description: "The albums you play most, and the playlists and collections you start music from.", kinds: ["albums", "labels", "playlists", "collections"] },
  genres: { title: "Genres", description: "What kind of music you play, when it came out and in which language.", kinds: ["genres", "subgenres", "decades", "release_years", "languages", "moods"] },
};

/** What a list is called until the server's answer says so. */
export const KIND_LABELS: Record<string, string> = {
  tracks: "Tracks",
  works: "Songs in all their versions",
  versions: "Recording versions",
  artists: "Artists",
  featured_artists: "Featured artists",
  producers: "Producers",
  remixers: "Remixers",
  composers: "Composers",
  songwriters: "Songwriters",
  albums: "Albums",
  labels: "Record labels",
  playlists: "Playlists",
  collections: "Collections",
  genres: "Genres",
  subgenres: "Subgenres",
  decades: "Decades",
  release_years: "Release years",
  languages: "Languages",
  moods: "Moods",
};

/** Said when a list is empty although something was played: what has to be known for it. */
export const KIND_NEEDS: Record<string, string> = {
  works: "Songs are put together once their versions were confirmed, and none of yours were.",
  versions: "Nothing you played is marked as a version: no covers, live recordings, remixes and the like.",
  featured_artists: "Nothing you played names a featured artist.",
  producers: "Nothing you played has credits for its producers.",
  remixers: "Nothing you played has credits for a remixer.",
  composers: "Nothing you played names its composer.",
  songwriters: "Nothing you played has credits for its songwriters.",
  labels: "Nothing you played names its record label.",
  playlists: "You started nothing from a playlist.",
  collections: "You started nothing from a collection.",
  genres: "Nothing you played has a genre tag.",
  subgenres: "Nothing you played has a subgenre.",
  decades: "Nothing you played says when it came out.",
  release_years: "Nothing you played says when it came out.",
  languages: "The language of what you played isn’t known.",
  moods: "None of the music you played was analyzed for what it sounds like.",
};

/** How the first place is said for each order: "You played Nena most". */
const FIRST: Record<string, (name: string, value: string) => string> = {
  plays: (name, value) => `You played ${name} most: ${value}`,
  listened_ms: (name, value) => `You listened to ${name} longest: ${value}`,
  active_days: (name, value) => `You played ${name} on the most days: ${value}`,
  completion_rate: (name, value) => `You played ${name} to the end most often: ${value} of the plays`,
  replay_rate: (name, value) => `You came back to ${name} most: ${value} of the plays were repeats`,
  recent_plays: (name, value) => `Lately you played ${name} most: ${value} in the last 30 days`,
  rating: (name, value) => `You rated ${name} highest: ${value} on average`,
  consistency: (name, value) => `You played ${name} most steadily: in ${value} of the weeks`,
  skips: (name, value) => `You skipped ${name} most often: ${value}`,
};

const unitOf = (result: InsightsResult, metric: string): string => {
  const unit = result.columns.find((c) => c.key === metric)?.unit ?? "count";
  if (metric === "recent_plays") return "plays";
  return unit === "count" ? countUnit("count", metric) : unit;
};

/** A value of a list in its unit; with `noun`, "212 plays" instead of "212". */
export function cellText(result: InsightsResult, metric: string, value: ResultValue | undefined, noun = false): string {
  const n = numberOf(value?.value);
  return n === null ? UNKNOWN : formatValue(n, unitOf(result, metric), { noun });
}

/** The same for a line under the name, where no heading says what it is: "15 min", "75% to the end". */
export function underText(result: InsightsResult, metric: string, value: ResultValue | undefined): string {
  const n = numberOf(value?.value);
  if (metric === "completion_rate") return n === null ? "Not known how often to the end" : `${formatValue(n, "percent")} to the end`;
  if (metric === "plays") return cellText(result, metric, value, true);
  if (metric === "listened_ms") return n === null ? "Time not known" : cellText(result, metric, value);
  return `${result.columns.find((c) => c.key === metric)?.label ?? metric}: ${cellText(result, metric, value)}`;
}

export interface RankedRow {
  /** Stable in the list: the id, or what it is called when it has none. */
  key: string;
  id: string | null;
  label: string;
  detail: string | null;
  image: string | null;
  rank: number | null;
  /** In words ("Up 3", "New"); undefined when there is nothing to compare with. */
  moved: number | null | undefined;
  drill: FilterNode | null;
  values: Record<string, ResultValue>;
  /** Percent of everything played in these days; null with too little to say it. */
  share: number | null;
  /** "14 before", in the order's measure: beside a change of place, "Up 2" would say two things. */
  before: string | null;
}

/** Which measure the part of one's listening is taken of. */
export const shareMetric = (order: string): "plays" | "listened_ms" => (order === "listened_ms" ? "listened_ms" : "plays");

export const tooLittle = (result: InsightsResult): boolean => result.warnings.some((w) => w.code === "too_little_data");

/** Whether the earlier period has anything, so that "New" says something. */
function comparesWithSomething(result: InsightsResult): boolean {
  return result.comparison !== null && (numberOf(result.totals.plays?.previous) ?? 0) > 0;
}

export function rankedRows(ranking: Ranking): RankedRow[] {
  const result = ranking.answer;
  const dimension = result.columns.find((c) => c.kind === "dimension")?.key ?? Object.keys(result.rows[0]?.keys ?? {})[0];
  const compares = comparesWithSomething(result);
  const of = shareMetric(ranking.order);
  const whole = tooLittle(result) ? 0 : (numberOf(result.totals[of]?.value) ?? 0);
  return result.rows.map((row): RankedRow => {
    const name = row.keys[dimension];
    const part = numberOf(row.values[of]?.value);
    const value = row.values[ranking.order];
    const previous = compares ? numberOf(value?.previous) : null;
    return {
      key: name.id ?? `:${name.label}`,
      id: name.id,
      label: name.label,
      detail: name.detail,
      image: name.image,
      rank: row.rank,
      moved: compares && name.id !== null ? row.rank_change : undefined,
      drill: row.drill,
      values: row.values,
      share: whole > 0 && part !== null ? (part / whole) * 100 : null,
      before: previous ? `${formatValue(previous, unitOf(result, ranking.order), { noun: false })} before` : null,
    };
  });
}

/** The answer in one sentence: "You played Nena most: 212 plays, 14% of all you played. Falco follows with 180 plays.", or
 *  "You played Nena and Falco most: 12 plays each." */
export function leadText(ranking: Ranking, rows: readonly RankedRow[], first: boolean): string | null {
  const known = rows.filter((r) => r.id !== null && numberOf(r.values[ranking.order]?.value));
  const [top, next] = known;
  if (!first || !top) return null;
  const value = (r: RankedRow) => cellText(ranking.answer, ranking.order, r.values[ranking.order], true);
  const write = FIRST[ranking.order] ?? ((name: string, v: string) => `${name} comes first: ${v}`);
  const counted = ranking.order === "plays" || ranking.order === "listened_ms";
  if (next && counted && numberOf(next.values[ranking.order]?.value) === numberOf(top.values[ranking.order]?.value)) {
    const also = known.filter((r) => numberOf(r.values[ranking.order]?.value) === numberOf(top.values[ranking.order]?.value));
    return also.length > 3 ? null : `${write(listed(also.map((r) => inText(r.label))), value(top))} each.`;
  }
  const part = counted && top.share !== null ? `, ${formatValue(top.share, "percent")} of all you played` : "";
  return `${write(inText(top.label), value(top))}${part}.${next && counted ? ` ${inText(next.label)} follows with ${value(next)}.` : ""}`;
}

/** "1 to 50 of 212". */
export function placeText(offset: number, shown: number, total: number | null): string {
  if (shown === 0) return "Nothing more.";
  if (offset === 0 && shown === total) return total === 1 ? "" : `All ${total.toLocaleString("en-US")}`;
  const range = `${(offset + 1).toLocaleString("en-US")} to ${(offset + shown).toLocaleString("en-US")}`;
  return total === null ? range : `${range} of ${total.toLocaleString("en-US")}`;
}

/** Columns beside the place and the name: the order's own measure first, then plays and time. */
export function columnsFor(order: string): string[] {
  return [...new Set([order, "plays", "listened_ms", "completion_rate"])];
}

