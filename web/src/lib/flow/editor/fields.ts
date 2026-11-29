/** Field helpers for the configuration form: visibility (`show_if`), current values, emptiness and required checks. */
import type { FlowField, FlowNodeType } from "../types";

/** The stored placeholder for a secret that has a value (contract §4: the value itself is never returned). */
export const SECRET_SET = "__set__";

export function fieldValue(field: FlowField, config: Record<string, unknown>): unknown {
  return field.key in config ? config[field.key] : field.default;
}

/** `show_if: {field, equals}` hides the field unless the other field has that value (a list means "any of these"). */
export function isFieldVisible(field: FlowField, config: Record<string, unknown>, fields: FlowField[]): boolean {
  if (!field.show_if) return true;
  const other = fields.find((f) => f.key === field.show_if?.field);
  const current = other ? fieldValue(other, config) : config[field.show_if.field];
  const expected = field.show_if.equals;
  if (Array.isArray(expected)) return expected.some((e) => e === current);
  return current === expected;
}

export function isEmptyValue(value: unknown): boolean {
  if (value === null || value === undefined) return true;
  if (typeof value === "string") return value.trim() === "";
  if (Array.isArray(value)) return value.length === 0;
  if (typeof value === "object") return Object.keys(value as object).length === 0;
  return false;
}

/** Keys of visible required fields that have no value (the server reports these too; this is the instant hint). */
export function missingRequired(nt: FlowNodeType, config: Record<string, unknown>): string[] {
  return nt.fields.filter((f) => f.required && isFieldVisible(f, config, nt.fields) && isEmptyValue(fieldValue(f, config))).map((f) => f.key);
}

/** True when the text holds a `{{ … }}` expression. */
export function hasExpression(value: unknown): boolean {
  return typeof value === "string" && /\{\{[\s\S]*?\}\}/.test(value);
}

/** Per-node retry (contract §6), stored at `config.retry`; absent means "use the workflow's default". */
export interface RetryPolicy {
  attempts: number;
  backoff_s: number;
}

export const RETRY_KEY = "retry";

export function readRetry(config: Record<string, unknown>): RetryPolicy | null {
  const raw = config[RETRY_KEY];
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const attempts = Number(r.attempts);
  const backoff = Number(r.backoff_s);
  return {
    attempts: Number.isFinite(attempts) ? Math.min(5, Math.max(0, Math.round(attempts))) : 0,
    backoff_s: Number.isFinite(backoff) ? Math.max(1, Math.round(backoff)) : 30,
  };
}
