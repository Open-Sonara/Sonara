/**
 * Sonara Time Machine (Phase 41), W3: life chapters (`/timemachine/chapters`). A chapter is a stretch of the person's
 * life they name themselves, with approximate dates (a year, a month or a day; no end means ongoing), a description,
 * notes, tags, an image and references. Nothing is inferred from listening. Each chapter is a period
 * (`chapter:<id>`) for soundtracks, statistics and comparisons; W1's timeline draws chapters from the same API.
 * Chapters change through `timemachine.memory.updated` (realtime), so their keys sit under `timeMachineKeys.memories`.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import type { ApproxPrecision } from "./approx";
import type { TimeMachineImage } from "./images";
import type { Reference, ReferenceInput } from "./references";
import { timeMachineKeys } from "./realtime";
import type { LocalDay } from "./types";

export interface Chapter {
  id: UUID;
  title: string;
  description: string | null;
  /** The start as named (`2015`, `2015-09`, `2015-09-01`). */
  start: string;
  /** The end as named; null while the chapter is ongoing. */
  end: string | null;
  start_day: LocalDay;
  end_day: LocalDay | null;
  start_precision: ApproxPrecision;
  end_precision: ApproxPrecision | null;
  ongoing: boolean;
  /** "September 2015 to 2019", "Since June 2020". */
  label: string;
  /** `chapter:<id>` */
  period: string;
  image: TimeMachineImage | null;
  notes: string | null;
  tags: string[];
  refs_count: number;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  /** On single answers. */
  refs?: Reference[];
}

export interface ChapterInput {
  title: string;
  start: string;
  end: string | null;
  description: string | null;
  notes: string | null;
  tags: string[];
  image_id: UUID | null;
  refs?: ReferenceInput[];
}

export const CHAPTER_LIMITS = { title: 200, description: 5000, notes: 20000, tags: 20, tag: 40 } as const;

const BASE = "/timemachine/chapters";

export const chapterKeys = {
  all: [...timeMachineKeys.memories, "chapters"] as const,
  list: (tag: string | null) => [...timeMachineKeys.memories, "chapters", "list", tag ?? ""] as const,
  detail: (id: string) => [...timeMachineKeys.memories, "chapters", "detail", id] as const,
};

export const chaptersApi = {
  list: (filters: { tag?: string | null; first?: LocalDay | null; last?: LocalDay | null } = {}) =>
    api.get<{ items: Chapter[] }>(BASE, { query: { tag: filters.tag || undefined, first: filters.first || undefined, last: filters.last || undefined } }),
  get: (id: UUID) => api.get<Chapter>(`${BASE}/${id}`),
  create: (body: ChapterInput) => api.post<Chapter>(BASE, body),
  update: (id: UUID, changes: Partial<ChapterInput>) => api.patch<Chapter>(`${BASE}/${id}`, changes),
  remove: (id: UUID) => api.delete<void>(`${BASE}/${id}`),
};

/**
 * A chapter's colour: one of the theme's chart tokens, picked from its id so it stays the same wherever it's drawn
 * (lists, its page, the timeline). Nothing is stored; themes that change the chart tokens change it too.
 */
export const CHAPTER_TOKENS = ["--chart-1", "--chart-2", "--chart-3", "--chart-4", "--chart-5"] as const;

export function chapterToken(id: string): (typeof CHAPTER_TOKENS)[number] {
  let hash = 0;
  for (let i = 0; i < id.length; i++) hash = (hash * 31 + id.charCodeAt(i)) >>> 0;
  return CHAPTER_TOKENS[hash % CHAPTER_TOKENS.length];
}

export function chapterColor(id: string): string {
  return `var(${chapterToken(id)})`;
}

/** Tags from a comma-separated text as the server keeps them: lower case, single spaces, each once, at most 40 characters. */
export function cleanTags(text: string): string[] {
  const seen = new Set<string>();
  for (const part of text.split(",")) {
    const tag = part.split(/\s+/).filter(Boolean).join(" ").toLowerCase().slice(0, CHAPTER_LIMITS.tag);
    if (tag) seen.add(tag);
  }
  return [...seen];
}
