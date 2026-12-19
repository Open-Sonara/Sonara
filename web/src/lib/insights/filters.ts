/**
 * Sonara Insights (Phase 43): filters in the address and in words. A filter is a tree (`{"all": [...]}`, `{"any": [...]}`,
 * `{"not": ...}` or a condition); the server checks it and names what is wrong. Pages show the parts that all have to be
 * true one by one, so a tree is taken apart at its first `all`.
 * Not desktop-synced; no `next/*` imports.
 */
import { formatBytes, formatDuration } from "@/lib/utils/format";
import { formatCount, formatDay, formatListening, monthName } from "@/lib/stats/stats";
import type { AddressReader } from "./period";
import type { Condition, FieldInfo, FilterNode, FilterOp, FilterValue, Grain } from "./types";

/** The server's limits. */
export const MAX_DEPTH = 5;
export const MAX_CONDITIONS = 60;
/** The longest filter an address holds; a longer one has to be saved to be shared. */
export const MAX_ADDRESS = 4000;

const OPS: ReadonlySet<string> = new Set<FilterOp>(["eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "between", "contains", "not_contains", "empty", "not_empty"]);
const FIELD = /^[a-z][a-z0-9_.]{0,63}$/;

export function isCondition(node: FilterNode): node is Condition {
  return "field" in node;
}

const plain = (v: unknown): v is string | number => typeof v === "string" || (typeof v === "number" && Number.isFinite(v));

function readValue(value: unknown): value is FilterValue {
  return plain(value) || typeof value === "boolean" || (Array.isArray(value) && value.length > 0 && value.length <= 200 && value.every(plain));
}

/** `raw` as a filter, if it has the shape of one (what it means is for the server to check). */
function read(raw: unknown, depth: number, count: { left: number }): FilterNode | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw) || depth > MAX_DEPTH) return null;
  const node = raw as Record<string, unknown>;
  if ("field" in node) {
    count.left -= 1;
    const { field, op, value } = node;
    if (count.left < 0 || typeof field !== "string" || !FIELD.test(field) || typeof op !== "string" || !OPS.has(op)) return null;
    if (op === "empty" || op === "not_empty") return value === undefined || value === null ? { field, op } : null;
    return readValue(value) ? { field, op: op as FilterOp, value } : null;
  }
  if ("not" in node) {
    const inner = read(node.not, depth + 1, count);
    return inner && { not: inner };
  }
  const key = "all" in node ? "all" : "any" in node ? "any" : null;
  const list = key ? node[key] : null;
  if (!key || !Array.isArray(list) || list.length === 0) return null;
  const parts: FilterNode[] = [];
  for (const item of list) {
    const part = read(item, depth + 1, count);
    if (!part) return null;
    parts.push(part);
  }
  return key === "all" ? { all: parts } : { any: parts };
}

/** The filter in an address (`?filter=<JSON>`); null when there is none or it can't be read. */
export function parseFilter(address: AddressReader): FilterNode | null {
  const text = address.get("filter");
  if (!text || text.length > MAX_ADDRESS) return null;
  try {
    return read(JSON.parse(text), 1, { left: MAX_CONDITIONS });
  } catch {
    return null;
  }
}

/** How an address holds a filter; null: nothing to hold, or too long for an address. */
export function filterText(node: FilterNode | null): string | null {
  if (!node) return null;
  const text = JSON.stringify(node);
  return text.length <= MAX_ADDRESS ? text : null;
}

/** The parts that all have to be true. */
export function partsOf(node: FilterNode | null | undefined): FilterNode[] {
  if (!node) return [];
  return "all" in node ? node.all.flatMap(partsOf) : [node];
}

/** One filter of parts that all have to be true; null for none. */
export function allOf(parts: readonly FilterNode[]): FilterNode | null {
  const seen = new Set<string>();
  const kept = parts.filter((part) => {
    const text = JSON.stringify(part);
    return seen.has(text) ? false : Boolean(seen.add(text));
  });
  if (kept.length === 0) return null;
  return kept.length === 1 ? kept[0] : { all: kept };
}

/** Both have to be true: a page's filter and a row's `drill`. */
export function both(a: FilterNode | null | undefined, b: FilterNode | null | undefined): FilterNode | null {
  return allOf([...partsOf(a), ...partsOf(b)]);
}

export function withoutPart(node: FilterNode | null, index: number): FilterNode | null {
  return allOf(partsOf(node).filter((_, i) => i !== index));
}

/** The field names a filter uses. */
export function fieldsOf(node: FilterNode): Set<string> {
  if (isCondition(node)) return new Set([node.field]);
  if ("not" in node) return fieldsOf(node.not);
  return new Set(("all" in node ? node.all : node.any).flatMap((n) => [...fieldsOf(n)]));
}

/** What of a filter some data can be filtered by. A filter is kept from page to page, and not every page has every field. */
export function usableFilter(node: FilterNode | null, fields: readonly FieldInfo[]): { filter: FilterNode | null; left: FilterNode[] } {
  const known = new Set(fields.map((f) => f.key));
  const parts = partsOf(node);
  const usable = (part: FilterNode) => [...fieldsOf(part)].every((f) => known.has(f));
  return { filter: allOf(parts.filter(usable)), left: parts.filter((p) => !usable(p)) };
}

// --- in words ---------------------------------------------------------------------------------------------------------

const WORDS: Record<FilterOp, string> = {
  eq: "is",
  ne: "is not",
  in: "is",
  not_in: "is not",
  gt: "is more than",
  gte: "is at least",
  lt: "is less than",
  lte: "is at most",
  between: "is between",
  contains: "contains",
  not_contains: "doesn’t contain",
  empty: "isn’t known",
  not_empty: "is known",
};
const TIME_WORDS: Partial<Record<FilterOp, string>> = { gt: "is after", gte: "is from", lt: "is before", lte: "is until" };

/** How a field is compared, in words ("is", "is after"). */
export function opText(op: FilterOp, field: Pick<FieldInfo, "kind">): string {
  return (field.kind === "time" && TIME_WORDS[op]) || WORDS[op];
}

/** A time as filters write it ("2026-03-02", "2026-03", "2026-Q1"), in words. */
export function timeText(value: string, grain: Grain | null): string {
  if (grain === "day") return formatDay(value);
  if (grain === "week") return `the week of ${formatDay(value)}`;
  const month = /^(\d{4})-(\d{2})$/.exec(value);
  if (month) return `${monthName(Number(month[2]))} ${month[1]}`;
  const quarter = /^(\d{4})-Q([1-4])$/.exec(value);
  return quarter ? `Q${quarter[2]} ${quarter[1]}` : value;
}

/** What a thing is called whose name isn't there. */
export const GONE = "something no longer in your library";
/** Where `labels` holds the name of a value the vocabulary doesn't list (a codec, a device): codes of two fields may be the same. */
export const valueName = (field: string, code: string) => `${field}:${code}`;

function valueText(value: string | number | boolean, field: FieldInfo, labels: Readonly<Record<string, string>>, unknown: string): string {
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "number") {
    // "4:30", not "4 min"; and 1990 is a year, not a count.
    if (field.unit === "ms") return value < 3_600_000 && value % 60_000 ? formatDuration(value / 1000) : formatListening(value);
    if (field.unit === "bytes") return formatBytes(value);
    if (field.unit === "percent") return `${value} %`;
    return !field.unit && field.maximum !== null && field.maximum <= 9999 ? String(value) : formatCount(value);
  }
  if (field.kind === "time") return timeText(value, field.grain);
  if (field.kind === "entity") return labels[value] ?? unknown;
  return field.values.find((v) => v.id === value)?.label ?? (field.kind === "text" ? `“${value}”` : (labels[valueName(field.key, value)] ?? value));
}

function join(words: string[], last: string): string {
  if (words.length < 2) return words[0] ?? "";
  if (words.length > 4) return `${words.slice(0, 3).join(", ")} ${last} ${words.length - 3} more`;
  return `${words.slice(0, -1).join(", ")} ${last} ${words[words.length - 1]}`;
}

/**
 * A filter in words: "Weekday is Saturday or Sunday". `labels`: the names an answer gives (`result.labels`). `unknown`: what
 * stands for a name that isn't there ("…" while it's on its way).
 */
export function nodeText(node: FilterNode, fields: readonly FieldInfo[], labels: Readonly<Record<string, string>> = {}, unknown = GONE): string {
  const text = (n: FilterNode) => (isCondition(n) || "not" in n ? nodeText(n, fields, labels, unknown) : `(${nodeText(n, fields, labels, unknown)})`);
  if ("not" in node) return `not (${nodeText(node.not, fields, labels, unknown)})`;
  if ("all" in node) return node.all.map(text).join(" and ");
  if ("any" in node) return node.any.map(text).join(" or ");
  const field = fields.find((f) => f.key === node.field);
  if (!field) return node.field;
  const word = opText(node.op, field);
  if (node.value === undefined) return `${field.label} ${word}`;
  if (!Array.isArray(node.value)) return `${field.label} ${word} ${valueText(node.value, field, labels, unknown)}`;
  const values = node.value.map((v) => valueText(v, field, labels, unknown));
  return `${field.label} ${word} ${join(values, node.op === "between" ? "and" : "or")}`;
}
