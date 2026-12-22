"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the document being edited, its undo history (Flow's `history.ts`), what was saved,
 * and the draft kept in this browser after every pause. Saving lives in `use-save.ts`.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { canRedo, canUndo, commit, createHistory, redo, replacePresent, undo, type History } from "@/lib/flow/editor/history";
import { dropDraft, writeDraft } from "@/lib/viz-app/editor/draft";
import type { Doc } from "@/lib/viz-app/editor/edit";

const DRAFT_PAUSE_MS = 700;

export interface EditorStart {
  /** Where it is saved: its reference, or "new" until it is saved once. */
  key: string;
  doc: Doc;
  /** What the server has (null for a new one). */
  saved: Doc | null;
  /** For a new one: what it holds before anybody changed it (the blank preset, or the copy it starts from). Leaving that
   * loses nothing, so it isn't an unsaved change. */
  base?: Doc;
  version: number;
}

export type Change = (doc: Doc) => Doc;

export function same(a: Doc | null, b: Doc | null): boolean {
  return a === b || (a !== null && b !== null && JSON.stringify(a) === JSON.stringify(b));
}

export function useEditorState(start: EditorStart, user: string) {
  const [history, setHistory] = useState<History<Doc>>(() => createHistory(start.doc));
  const [saved, setSaved] = useState<Doc | null>(start.saved);
  const [version, setVersion] = useState(start.version);
  const [draftKept, setDraftKept] = useState(true);
  const doc = history.present;
  const base = start.base ?? null;
  const dirty = useMemo(() => !same(doc, saved ?? base), [doc, saved, base]);

  /** A change as one undo step; changes with the same `key` within a second are one step (a slider being dragged). */
  const change = useCallback((fn: Change, key?: string) => {
    setHistory((h) => {
      const next = fn(h.present);
      return next === h.present ? h : commit(h, next, { key: key ?? null, now: Date.now() });
    });
  }, []);
  /** The present changes without a new step (what follows the first move of a drag). */
  const replace = useCallback((fn: Change) => setHistory((h) => replacePresent(h, fn(h.present))), []);
  const back = useCallback(() => setHistory((h) => undo(h)), []);
  const forward = useCallback(() => setHistory((h) => redo(h)), []);

  /** Back to what is saved, as a step that can be undone. */
  const reset = useCallback(() => {
    if (saved) setHistory((h) => commit(h, saved, { now: Date.now() }));
  }, [saved]);

  /** The server took it: this is what it has now. */
  const took = useCallback((doc: Doc, next: number, replaceDoc = false) => {
    setSaved(doc);
    setVersion(next);
    if (replaceDoc) setHistory((h) => replacePresent(h, doc));
  }, []);

  /** Somebody else's version replaces everything here (the history starts again). */
  const takeTheirs = useCallback((doc: Doc, next: number) => {
    setSaved(doc);
    setVersion(next);
    setHistory(createHistory(doc));
  }, []);

  // The draft, after every pause; none while it is what is saved.
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    if (pending.current) clearTimeout(pending.current);
    pending.current = setTimeout(() => {
      if (!dirty) dropDraft(user, start.key);
      else setDraftKept(writeDraft(user, start.key, { version, at: Date.now(), doc }));
    }, DRAFT_PAUSE_MS);
    return () => {
      if (pending.current) clearTimeout(pending.current);
    };
  }, [doc, dirty, version, user, start.key]);

  const dropLocal = useCallback(() => dropDraft(user, start.key), [user, start.key]);

  return {
    doc,
    saved,
    version,
    dirty,
    draftKept,
    canUndo: canUndo(history),
    canRedo: canRedo(history),
    change,
    replace,
    undo: back,
    redo: forward,
    reset,
    took,
    takeTheirs,
    dropLocal,
  };
}

export type EditorState = ReturnType<typeof useEditorState>;
