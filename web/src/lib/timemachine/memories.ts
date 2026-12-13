/**
 * Sonara Time Machine (Phase 41), W3: memories (`/timemachine/memories`). Only people write memories: a title, a note,
 * an optional date (exact, approximate or a range), tags, an image, a reminder and references to the music. They are
 * always shown as the person's own words ("Written by you"), apart from anything Sonara generates. Keys sit under
 * `timeMachineKeys.memories` (refreshed by `timemachine.memory.updated`).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import type { TimeMachineImage } from "./images";
import type { Reference, ReferenceInput, ReferenceKind } from "./references";
import { timeMachineKeys } from "./realtime";
import type { LocalDay } from "./types";

export type MemoryDatePrecision = "day" | "month" | "year" | "range";

export interface MemoryDate {
  start: LocalDay;
  end: LocalDay;
  precision: MemoryDatePrecision;
  /** `2017`, `2017-06`, `2017-06-12`, or `2017-06-01..2017-08-31` for a range. */
  text: string;
  /** How it reads ("June 2017", "1 June 2017 to 31 August 2017"). */
  label: string;
}

export interface Memory {
  id: UUID;
  title: string | null;
  note: string | null;
  written_by: "you";
  image: TimeMachineImage | null;
  date: MemoryDate | null;
  tags: string[];
  remind_on: LocalDay | null;
  refs_count: number;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  refs?: Reference[];
}

export interface MemoryPage {
  items: Memory[];
  next_cursor: string | null;
}

/** What a memory form sends (`date` or `date_from`/`date_to`, never both). */
export interface MemoryInput {
  title?: string | null;
  note?: string | null;
  image_id?: UUID | null;
  date?: string | null;
  date_from?: string | null;
  date_to?: string | null;
  tags?: string[];
  remind_on?: LocalDay | null;
  refs?: ReferenceInput[];
}

export interface MemoryFilters {
  tag?: string | null;
  q?: string | null;
  first?: LocalDay | null;
  last?: LocalDay | null;
  ref_kind?: ReferenceKind | null;
  ref_id?: UUID | null;
  ref_key?: string | null;
  reminders?: boolean;
  order?: "date" | "created";
}

export const MEMORY_LIMITS = { title: 200, note: 20000 } as const;

const BASE = "/timemachine/memories";

function filterKey(f: MemoryFilters): string {
  return JSON.stringify([f.tag ?? "", f.q ?? "", f.first ?? "", f.last ?? "", f.ref_kind ?? "", f.ref_id ?? "", f.ref_key ?? "", Boolean(f.reminders), f.order ?? "date"]);
}

export const memoryKeys = {
  all: timeMachineKeys.memories,
  list: (filters: MemoryFilters) => [...timeMachineKeys.memories, "list", filterKey(filters)] as const,
  detail: (id: string) => [...timeMachineKeys.memories, "detail", id] as const,
};

export const memoriesApi = {
  list: (filters: MemoryFilters = {}, cursor?: string | null, limit = 30) =>
    api.get<MemoryPage>(BASE, {
      query: {
        tag: filters.tag || undefined,
        q: filters.q || undefined,
        first: filters.first || undefined,
        last: filters.last || undefined,
        ref_kind: filters.ref_kind || undefined,
        ref_id: filters.ref_id || undefined,
        ref_key: filters.ref_key || undefined,
        reminders: filters.reminders || undefined,
        order: filters.order && filters.order !== "date" ? filters.order : undefined,
        limit,
        cursor: cursor || undefined,
      },
    }),
  get: (id: UUID) => api.get<Memory>(`${BASE}/${id}`),
  create: (body: MemoryInput) => api.post<Memory>(BASE, body),
  update: (id: UUID, changes: MemoryInput) => api.patch<Memory>(`${BASE}/${id}`, changes),
  remove: (id: UUID) => api.delete<void>(`${BASE}/${id}`),
};

/** "A memory" for memories without a title (the word the server uses in overviews and shares). */
export function memoryTitle(memory: Pick<Memory, "title">): string {
  return memory.title?.trim() || "A memory";
}

/** The date fields a form edits for a memory: none, one approximate date, or a range of two. */
export type DateMode = "none" | "one" | "range";

export function dateModeOf(date: MemoryDate | null): DateMode {
  if (!date) return "none";
  return date.precision === "range" ? "range" : "one";
}

/** The date fields to send for a mode (`date: null` removes the date). */
export function dateFields(mode: DateMode, one: string, from: string, to: string): Pick<MemoryInput, "date" | "date_from" | "date_to"> {
  if (mode === "one") return { date: one.trim() };
  if (mode === "range") return { date_from: from.trim(), date_to: to.trim() || from.trim() };
  return { date: null };
}

/** A memory as a JSON file to keep (client-side; the person's own data, without addresses or image files). */
export function memoryExport(memory: Memory): { fileName: string; json: string } {
  const body = {
    kind: "sonara.timemachine.memory",
    version: 1,
    exported_at: new Date().toISOString(),
    memory: {
      id: memory.id,
      title: memory.title,
      note: memory.note,
      written_by: "you",
      date: memory.date ? { text: memory.date.text, label: memory.date.label, precision: memory.date.precision } : null,
      tags: memory.tags,
      remind_on: memory.remind_on,
      image: memory.image ? { id: memory.image.id, width: memory.image.width, height: memory.image.height } : null,
      references: (memory.refs ?? []).map((r) => ({ kind: r.kind, label: r.label, subtitle: r.subtitle, status: r.status, key: r.key, data: r.data })),
      created_at: memory.created_at,
      updated_at: memory.updated_at,
    },
  };
  const slug = (memory.title ?? "memory").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "memory";
  return { fileName: `sonara-memory-${slug}.json`, json: `${JSON.stringify(body, null, 2)}\n` };
}

/** Download text as a file in the browser (nothing is uploaded). */
export function downloadText(fileName: string, text: string, type = "application/json"): void {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = fileName;
  document.body.append(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 2000);
}
