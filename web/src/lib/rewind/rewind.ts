import type { Preferences, QuizDifficulty, RewindCard, RewindCardType, RewindKind, RewindPeriods, RewindPersonality, RewindQuiz, RewindReport, RewindScope, RewindWeek } from "@/lib/api/types";
import { COLLECTION_INSIGHTS } from "@/lib/collections/insights";
import { QUALITY_INSIGHTS } from "@/lib/quality/automation";
import { CARD_TYPES } from "./card-types";

// --- periods ------------------------------------------------------------------------------------------------------

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const SHORT_MONTHS = MONTHS.map((m) => m.slice(0, 3));

const pad = (n: number) => String(n).padStart(2, "0");

export const yearKey = (year: number) => String(year);
export const quarterKey = (year: number, quarter: number) => `${year}-Q${quarter}`;
export const monthKey = (year: number, month: number) => `${year}-${pad(month)}`;

/** The ISO 8601 week a local date belongs to (weeks start on Monday; week 1 holds the first Thursday). */
export function isoWeek(date: Date): { year: number; week: number } {
  const d = new Date(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()));
  const day = d.getUTCDay() || 7;
  d.setUTCDate(d.getUTCDate() + 4 - day);
  const yearStart = new Date(Date.UTC(d.getUTCFullYear(), 0, 1));
  const week = Math.ceil(((d.getTime() - yearStart.getTime()) / 86_400_000 + 1) / 7);
  return { year: d.getUTCFullYear(), week };
}

export function weekKey(date: Date): string {
  const { year, week } = isoWeek(date);
  return `${year}-W${pad(week)}`;
}

export function customKey(from: string, to: string): string {
  return `${from}..${to}`;
}

/** The ISO week a day (YYYY-MM-DD) belongs to, or null for an invalid day: "2026-11-29" → "2026-W48". */
export function weekKeyOfDay(day: string): string | null {
  if (!validDate(day)) return null;
  const [y, m, d] = day.split("-").map(Number);
  return weekKey(new Date(y, m - 1, d));
}

/** "May 19 – 25" or "Dec 29 – Jan 4, 2026" for the week starting on `firstDay` (a Monday, YYYY-MM-DD). */
export function weekRange(firstDay: string): string {
  const [y, m, d] = firstDay.split("-").map(Number);
  const start = new Date(Date.UTC(y, m - 1, d));
  const end = new Date(Date.UTC(y, m - 1, d + 6));
  const sameMonth = start.getUTCMonth() === end.getUTCMonth();
  const sameYear = start.getUTCFullYear() === end.getUTCFullYear();
  const startText = `${SHORT_MONTHS[start.getUTCMonth()]} ${start.getUTCDate()}`;
  const endText = sameMonth ? String(end.getUTCDate()) : `${SHORT_MONTHS[end.getUTCMonth()]} ${end.getUTCDate()}`;
  return sameYear ? `${startText} – ${endText}` : `${startText} – ${endText}, ${end.getUTCFullYear()}`;
}

/** Weeks with listening grouped by ISO week-numbering year, newest first. */
export function weeksByYear(weeks: RewindWeek[]): { year: number; weeks: RewindWeek[] }[] {
  const groups = new Map<number, RewindWeek[]>();
  for (const w of [...weeks].sort((a, b) => b.year - a.year || b.week - a.week)) {
    const list = groups.get(w.year) ?? [];
    list.push(w);
    groups.set(w.year, list);
  }
  return [...groups.entries()].map(([year, list]) => ({ year, weeks: list }));
}

const DATE = /^\d{4}-\d{2}-\d{2}$/;

function validDate(value: string): boolean {
  if (!DATE.test(value)) return false;
  const [y, m, d] = value.split("-").map(Number);
  const date = new Date(Date.UTC(y, m - 1, d));
  return date.getUTCFullYear() === y && date.getUTCMonth() === m - 1 && date.getUTCDate() === d;
}

export type ParsedPeriod =
  | { kind: "year"; year: number }
  | { kind: "quarter"; year: number; quarter: number }
  | { kind: "month"; year: number; month: number }
  | { kind: "week"; year: number; week: number }
  | { kind: "lifetime" }
  | { kind: "custom"; from: string; to: string };

/** Reads a Rewind period key (2026 · 2026-Q4 · 2026-11 · 2026-W47 · all · 2026-01-15..2026-03-31), or null. */
export function parsePeriodKey(key: string): ParsedPeriod | null {
  if (key === "all") return { kind: "lifetime" };
  let m: RegExpMatchArray | null;
  if ((m = key.match(/^(\d{4})$/))) return { kind: "year", year: Number(m[1]) };
  if ((m = key.match(/^(\d{4})-Q([1-4])$/))) return { kind: "quarter", year: Number(m[1]), quarter: Number(m[2]) };
  if ((m = key.match(/^(\d{4})-(\d{2})$/)) && Number(m[2]) >= 1 && Number(m[2]) <= 12) return { kind: "month", year: Number(m[1]), month: Number(m[2]) };
  if ((m = key.match(/^(\d{4})-W(\d{2})$/)) && Number(m[2]) >= 1 && Number(m[2]) <= 53) return { kind: "week", year: Number(m[1]), week: Number(m[2]) };
  if ((m = key.match(/^(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$/)) && validDate(m[1]) && validDate(m[2]) && m[1] <= m[2]) return { kind: "custom", from: m[1], to: m[2] };
  return null;
}

function shortDate(day: string, withYear: boolean): string {
  const [y, m, d] = day.split("-").map(Number);
  return `${SHORT_MONTHS[m - 1]} ${d}${withYear ? `, ${y}` : ""}`;
}

/** "2026", "Q4 2026", "November 2026", "Week 47, 2026", "All time", "Jan 15 – Mar 31, 2026". */
export function periodTitle(key: string): string {
  const p = parsePeriodKey(key);
  if (!p) return key;
  switch (p.kind) {
    case "year":
      return String(p.year);
    case "quarter":
      return `Q${p.quarter} ${p.year}`;
    case "month":
      return `${MONTHS[p.month - 1]} ${p.year}`;
    case "week":
      return `Week ${p.week}, ${p.year}`;
    case "lifetime":
      return "All time";
    case "custom": {
      const sameYear = p.from.slice(0, 4) === p.to.slice(0, 4);
      return `${shortDate(p.from, !sameYear)} – ${shortDate(p.to, true)}`;
    }
  }
}

export const KIND_LABELS: Record<RewindKind, string> = {
  week: "Week",
  month: "Month",
  quarter: "Quarter",
  year: "Year",
  lifetime: "All time",
  custom: "Custom range",
};

const SCOPE_KEY = /^(artist|genre):([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i;

/** `artist:<id>` or `genre:<id>`, as the API and the page's address (`?about=`) name what a Rewind is about. */
export const scopeKey = (kind: RewindScope["kind"], id: string) => `${kind}:${id}`;

export function parseScopeKey(value: string | null | undefined): { kind: RewindScope["kind"]; id: string } | null {
  const m = value?.match(SCOPE_KEY);
  return m ? { kind: m[1].toLowerCase() as RewindScope["kind"], id: m[2] } : null;
}

/** Where a Rewind is shown: `/rewind/2026`, or `/rewind/2026?about=artist:<id>`. */
export function rewindHref(period: string, scope?: Pick<RewindScope, "kind" | "id"> | null): string {
  return `/rewind/${encodeURIComponent(period)}${scope ? `?about=${scopeKey(scope.kind, scope.id)}` : ""}`;
}

/** "2026", or "Night Coast, 2026" for the Rewind of one artist or genre. */
export function reportTitle(period: string, scope?: Pick<RewindScope, "name"> | null): string {
  return scope ? `${scope.name}, ${periodTitle(period)}` : periodTitle(period);
}

/** "your year", "your month"… for sentences. */
export function spanWords(kind: RewindKind): string {
  switch (kind) {
    case "year":
      return "your year";
    case "month":
      return "your month";
    case "quarter":
      return "your quarter";
    case "week":
      return "your week";
    case "lifetime":
      return "all your listening";
    default:
      return "this stretch";
  }
}

export function monthName(month: number): string {
  return MONTHS[month - 1] ?? String(month);
}

/** Every IANA zone name this browser knows, UTC first; empty when it can't list them (then any name can be typed). */
export function timeZones(): string[] {
  try {
    const supported = (Intl as unknown as { supportedValuesOf?: (key: "timeZone") => string[] }).supportedValuesOf;
    const zones = supported ? supported("timeZone") : [];
    if (zones.length === 0) return [];
    return ["UTC", ...zones.filter((z) => z !== "UTC")];
  } catch {
    return [];
  }
}

/** Whether a name has the shape of an IANA zone ("Europe/Berlin", "UTC", "America/Argentina/Buenos_Aires"); the server checks it for real. */
export function looksLikeTimeZone(value: string): boolean {
  return value.length > 0 && value.length <= 64 && /^[A-Za-z][A-Za-z0-9_+-]*(\/[A-Za-z0-9_+-]+)*$/.test(value);
}

/** Version insights a listener can turn off one by one (Phase 33), with what each shows. */
export const VERSION_INSIGHTS: { type: RewindCardType; label: string; description: string }[] = [
  { type: "top_composition", label: "Top song across versions", description: "The song you played most, counting all its versions." },
  { type: "version_mix", label: "Your version mix", description: "How much of your listening went to covers, remixes and edits, and your favorite kind." },
  { type: "top_original", label: "Top original", description: "The original recording you played most." },
  { type: "top_cover", label: "Top cover", description: "The cover you played most." },
  { type: "favorite_cover_artist", label: "Favorite cover artist", description: "Who performed the covers you played most." },
  { type: "favorite_remix", label: "Favorite remix", description: "The remix you played most." },
  { type: "favorite_remixer", label: "Favorite remixer", description: "The remixer whose remixes you played most." },
  { type: "most_versions", label: "Most versions", description: "The song with the most versions you played or liked." },
];

/** The Rewind choices kept in `preferences.rewind`: whether to show the listening personality (on by default) and
 * which version and (Phase 35) collection insights are turned off (`hidden_cards`). */
export function rewindPreferences(prefs: Pick<Preferences, "preferences"> | null | undefined): { showPersonality: boolean; hiddenCards: string[] } {
  const raw = prefs?.preferences?.rewind;
  const value = raw && typeof raw === "object" ? (raw as { show_personality?: unknown; hidden_cards?: unknown }) : {};
  const showPersonality = value.show_personality !== false;
  const known = new Set<string>(HIDEABLE_CARDS);
  const hiddenCards = Array.isArray(value.hidden_cards) ? value.hidden_cards.filter((c): c is string => typeof c === "string" && known.has(c)) : [];
  return { showPersonality, hiddenCards };
}

/** Insight cards a listener can turn off: version insights, then collection insights (Phase 35), then quality insights
 * (Phase 36). */
export const HIDEABLE_CARDS: string[] = [...VERSION_INSIGHTS.map((v) => v.type as string), ...COLLECTION_INSIGHTS.map((c) => c.type), ...QUALITY_INSIGHTS.map((q) => q.type)];

/** `hidden` with `type` turned on (removed) or off (added), in the order of {@link HIDEABLE_CARDS}. */
export function toggleHiddenCard(hidden: readonly string[], type: string, show: boolean): string[] {
  const next = new Set(hidden);
  if (show) next.delete(type);
  else next.add(type);
  return HIDEABLE_CARDS.filter((t) => next.has(t));
}

/** The browser's IANA time zone, if it reports one. */
export function browserTimeZone(): string | null {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return zone && zone.length <= 64 ? zone : null;
  } catch {
    return null;
  }
}

// --- the story ----------------------------------------------------------------------------------------------------

export { CARD_TYPES } from "./card-types";

export type StorySlide =
  | { kind: "card"; card: RewindCard }
  | { kind: "personality"; personality: RewindPersonality }
  /** Phase 19: a card a module adds, drawn from its source. */
  | { kind: "module"; moduleId: string; moduleName: string; title: string; source: string };

/** Module cards go after Sonara’s own cards and before the personality. */
export function withModuleSlides(slides: StorySlide[], extra: StorySlide[]): StorySlide[] {
  if (extra.length === 0) return slides;
  const last = slides[slides.length - 1];
  return last?.kind === "personality" ? [...slides.slice(0, -1), ...extra, last] : [...slides, ...extra];
}

/** The slides to show: only cards the report contains (never padded), then the personality when there is one. */
export function storySlides(report: Pick<RewindReport, "available" | "cards" | "personality">): StorySlide[] {
  if (!report.available) return [];
  const known = new Set<string>(CARD_TYPES);
  const slides: StorySlide[] = report.cards.filter((c) => known.has(c.type) && cardHasContent(c)).map((card) => ({ kind: "card" as const, card }));
  if (report.personality) slides.push({ kind: "personality", personality: report.personality });
  return slides;
}

/** Cards whose subject is missing (a deleted track) are left out instead of drawn half-empty. */
function cardHasContent(card: RewindCard): boolean {
  switch (card.type) {
    case "top_track":
    case "first_track":
    case "last_track":
    case "repeat_day":
    case "top_cover":
    case "top_original":
    case "favorite_remix":
    case "first_listen":
      return Boolean(card.track);
    case "tracks_discovered":
      return card.count > 0;
    case "favorite_cover_artist":
      return Boolean(card.artist) && card.plays > 0;
    case "top_composition":
      return card.versions >= 2 && card.recordings.length > 0;
    case "favorite_remixer":
      return Boolean(card.name) && card.plays > 0;
    case "new_favorites":
      return card.artists.length > 0;
    case "genre_shift":
      return Boolean(card.gained || card.lost);
    default:
      return true;
  }
}

export const SLIDE_TITLES: Record<RewindCardType | "personality", string> = {
  listening_time: "Listening time",
  variety: "Variety",
  albums_discovered: "Albums discovered",
  top_track: "Top track",
  top_artist: "Top artist",
  top_album: "Top album",
  top_genre: "Top genre",
  top_decade: "Top decade",
  longest_streak: "Longest streak",
  busiest_day: "Busiest day",
  top_hour: "Peak hour",
  first_track: "First track",
  last_track: "Last track",
  repeat_day: "On repeat",
  rising_artist: "Rising artist",
  new_favorites: "New favorites",
  genre_shift: "Genre shift",
  top_composition: "Top song across versions",
  version_mix: "Your version mix",
  top_original: "Top original",
  top_cover: "Top cover",
  favorite_cover_artist: "Favorite cover artist",
  favorite_remix: "Favorite remix",
  favorite_remixer: "Favorite remixer",
  most_versions: "Most versions",
  share_of_listening: "Part of your listening",
  tracks_discovered: "New to you",
  first_listen: "Your first listen",
  personality: "Listening personality",
};

export function slideTitle(slide: StorySlide): string {
  if (slide.kind === "module") return slide.title;
  return slide.kind === "personality" ? SLIDE_TITLES.personality : SLIDE_TITLES[slide.card.type];
}

/** 0.4567 → "46%". */
export function sharePercent(share: number): string {
  return `${Math.round(Math.max(0, Math.min(1, share)) * 100)}%`;
}

/** What a report's changes are measured against: a period that isn't over is compared with the same part of the one
 * before. */
export function beforeWords(report: Pick<RewindReport, "compared_with">): string {
  return report.compared_with?.same_part ? "the same part of the period before" : "the period before";
}

/** "+12% on the period before" / "−5%…" / null when there's nothing to compare. */
export function changeText(now: number, before: number | null | undefined, than = "the period before"): string | null {
  if (before === null || before === undefined || before <= 0) return null;
  const pct = Math.round(((now - before) / before) * 100);
  if (pct === 0) return `The same as ${than}`;
  return `${pct > 0 ? "+" : "−"}${Math.abs(pct)}% on ${than}`;
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

export function artworkSrc(id: string | null | undefined, size: 128 | 256 | 512 = 512): string | null {
  return id ? `/api/v1/artwork/${encodeURIComponent(id)}?size=${size}` : null;
}

// --- quizzes ------------------------------------------------------------------------------------------------------

/** Personal quizzes: what each difficulty changes (questions come from your own listening). */
export const DIFFICULTIES: { value: QuizDifficulty; label: string; description: string; multiplier: number }[] = [
  { value: "easy", label: "Easy", description: "Your most played music, 15-second clips.", multiplier: 1 },
  { value: "normal", label: "Normal", description: "Everything you played, 10-second clips.", multiplier: 1.5 },
  { value: "hard", label: "Hard", description: "Less played music, 5-second clips and closer choices: similar songs, nearby years and play counts.", multiplier: 2 },
  { value: "expert", label: "Expert", description: "Rarely played music, 3-second clips, and choices from the most similar artists and sound.", multiplier: 3 },
];

/** Challenges are about the library, not anyone's listening: songs are picked at random, so only the clips and choices change. */
export const CHALLENGE_DIFFICULTIES: Record<QuizDifficulty, string> = {
  easy: "Random songs from the library, 15-second clips and release years far apart.",
  normal: "Random songs from the library and 10-second clips.",
  hard: "Random songs from the library, 5-second clips, and choices from similar songs with closer release years.",
  expert: "Random songs from the library, 3-second clips, choices from the most similar artists and sound, and release years one apart.",
};

/** What the time bonus does, as the server scores it. */
export const TIME_BONUS_TEXT = "Up to 50% more points for answering within 10 seconds of a question appearing (an audio question’s clip doesn’t count). The server keeps the time.";

export function difficultyLabel(d: string): string {
  return DIFFICULTIES.find((x) => x.value === d)?.label ?? d;
}

/** All time, this week, every year with its quarters and months, and every week with listening (newest first). */
export function quizPeriodOptions(extra: string | null, periods: Pick<RewindPeriods, "years" | "weeks"> | undefined, now: Date = new Date()) {
  const options = new Map<string, string>([
    ["all", periodTitle("all")],
    [weekKey(now), `This week (${periodTitle(weekKey(now))})`],
  ]);
  for (const y of periods?.years ?? []) {
    options.set(yearKey(y.year), periodTitle(yearKey(y.year)));
    for (const q of y.quarters) options.set(quarterKey(y.year, q.quarter), periodTitle(quarterKey(y.year, q.quarter)));
    for (const m of y.months) options.set(monthKey(y.year, m.month), periodTitle(monthKey(y.year, m.month)));
  }
  for (const w of periods?.weeks ?? []) if (!options.has(w.key)) options.set(w.key, `${periodTitle(w.key)} (${weekRange(w.first_day)})`);
  if (extra && !options.has(extra)) options.set(extra, periodTitle(extra));
  return [...options.entries()].map(([value, label]) => ({ value, label }));
}

/** The first question not answered yet, or null when every one is. */
export function nextQuestion(quiz: Pick<RewindQuiz, "question_count" | "answers">): number | null {
  const answered = new Set(quiz.answers.map((a) => a.question));
  for (let i = 0; i < quiz.question_count; i++) if (!answered.has(i)) return i;
  return null;
}

export function accuracyText(accuracy: number): string {
  return `${Math.round(Math.max(0, Math.min(1, accuracy)) * 100)}%`;
}

/** "+150 points · streak 3" after an answer. */
export function answerSummary(result: { correct: boolean; points: number; streak: number }): string {
  if (!result.correct) return "No points this time; the streak starts over.";
  return `+${result.points.toLocaleString("en-US")} points${result.streak > 1 ? ` · streak ${result.streak}` : ""}`;
}

/** Questions whose answer would be given away by showing the media's metadata. */
export function hidesTitle(type: string): boolean {
  return type === "guess_song" || type === "genre_challenge";
}

export function challengeLink(origin: string, code: string): string {
  return `${origin.replace(/\/+$/, "")}/rewind/challenge/${encodeURIComponent(code)}`;
}
