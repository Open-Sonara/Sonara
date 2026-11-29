/**
 * Undo and redo for the editor: a plain past/present/future stack over immutable values. Typing into a field commits
 * with a key; commits with the same key within `windowMs` merge into one step, so a sentence is one undo, not forty.
 */
export interface History<T> {
  past: T[];
  present: T;
  future: T[];
  /** The key of the last commit and when it happened (for merging typing into one step). */
  lastKey: string | null;
  lastAt: number;
}

export const HISTORY_LIMIT = 100;
export const MERGE_WINDOW_MS = 1000;

export function createHistory<T>(present: T): History<T> {
  return { past: [], present, future: [], lastKey: null, lastAt: 0 };
}

export interface CommitOptions {
  /** Commits with the same key close together merge into one undo step. */
  key?: string | null;
  now?: number;
  windowMs?: number;
  limit?: number;
}

/** Records `next` as a new step (or merges it into the last one, see `key`). */
export function commit<T>(h: History<T>, next: T, options: CommitOptions = {}): History<T> {
  if (next === h.present) return h;
  const now = options.now ?? 0;
  const key = options.key ?? null;
  const windowMs = options.windowMs ?? MERGE_WINDOW_MS;
  if (key !== null && key === h.lastKey && now - h.lastAt <= windowMs && h.past.length > 0) {
    return { ...h, present: next, future: [], lastAt: now };
  }
  const limit = options.limit ?? HISTORY_LIMIT;
  const past = [...h.past, h.present];
  if (past.length > limit) past.splice(0, past.length - limit);
  return { past, present: next, future: [], lastKey: key, lastAt: now };
}

/** Changes the present without a new step (the rest of a drag after its first move was committed). */
export function replacePresent<T>(h: History<T>, next: T): History<T> {
  if (next === h.present) return h;
  return { ...h, present: next };
}

export function undo<T>(h: History<T>): History<T> {
  if (h.past.length === 0) return h;
  const previous = h.past[h.past.length - 1];
  return { past: h.past.slice(0, -1), present: previous, future: [h.present, ...h.future], lastKey: null, lastAt: 0 };
}

export function redo<T>(h: History<T>): History<T> {
  if (h.future.length === 0) return h;
  const [next, ...rest] = h.future;
  return { past: [...h.past, h.present], present: next, future: rest, lastKey: null, lastAt: 0 };
}

export function canUndo(h: History<unknown>): boolean {
  return h.past.length > 0;
}

export function canRedo(h: History<unknown>): boolean {
  return h.future.length > 0;
}
