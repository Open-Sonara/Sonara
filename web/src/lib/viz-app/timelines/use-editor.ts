"use client";

/**
 * Sonara Visualizer (Phase 44): the timeline editor's document. Undo and redo over every change, a draft on this device
 * while changes aren't saved (decisions §13), saving with the version it was made from, and what happens when somebody
 * saved in between (on another device, in another tab): their version is taken when nothing was changed here, else the
 * person chooses (take theirs, keep mine over it, or save mine as a copy).
 * Not desktop-synced; no `next/*` imports.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { canRedo, canUndo, commit, createHistory, type History, redo, replacePresent, undo } from "@/lib/flow/editor/history";
import type { TimelineDocument } from "@/lib/visualizer/scene/types";
import { savedMeanwhile, type TimelineChanges, type TimelineNote, timelinesApi, type VizTimelineDetail } from "./api";
import { type Draft, dropDraft, keepDraft, loadDraft } from "./draft";
import { documentBytes, sameDocument, TIMELINE_LIMITS } from "./edit";
import { rememberSaved } from "./use-timelines";

const DRAFT_AFTER_MS = 800;

export interface Conflict {
  /** The version saved in between. */
  theirs: number;
  /** Why we know: saving was refused, or the change arrived while this one wasn't saved. */
  how: "refused" | "arrived";
}

export interface TimelineEditorState {
  doc: TimelineDocument;
  /** The last saved timeline (name, switches, song, version). */
  saved: VizTimelineDetail;
  change(next: TimelineDocument, key?: string | null): void;
  /** The rest of a drag: no new undo step. */
  replace(next: TimelineDocument): void;
  undo(): void;
  redo(): void;
  canUndo: boolean;
  canRedo: boolean;
  dirty: boolean;
  /** Too big for the server (256 KB). */
  tooBig: boolean;
  saving: boolean;
  save(options?: { over?: number }): Promise<boolean>;
  saveAsCopy(): Promise<VizTimelineDetail | null>;
  /** Switches and the song: saved at once, the document's changes stay as they are. */
  setMeta(changes: Omit<TimelineChanges, "version" | "document">): Promise<boolean>;
  takeTheirs(): void;
  conflict: Conflict | null;
  notes: TimelineNote[];
  error: EditorError | null;
  clearError(): void;
  /** A draft of changes from an earlier visit, not restored yet. */
  draft: Draft | null;
  restoreDraft(): void;
  discardDraft(): void;
}

/** What went wrong, said once: a short title and the sentence. */
export interface EditorError {
  title: string;
  message: string;
}

export function useTimelineEditor(timeline: VizTimelineDetail, editable: boolean): TimelineEditorState {
  const queryClient = useQueryClient();
  const [saved, setSaved] = useState(timeline);
  const [history, setHistory] = useState<History<TimelineDocument>>(() => createHistory(timeline.document));
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState<Conflict | null>(null);
  const [notes, setNotes] = useState<TimelineNote[]>([]);
  const [error, setError] = useState<EditorError | null>(null);
  const [draft, setDraft] = useState<Draft | null>(() => {
    if (!editable) return null;
    const found = loadDraft(timeline.id);
    return found && !sameDocument(found.document, timeline.document) ? found : null;
  });
  const doc = history.present;
  const dirty = !sameDocument(doc, saved.document);
  const tooBig = useMemo(() => documentBytes(doc) > TIMELINE_LIMITS.bytes, [doc]);
  const id: UUID = timeline.id;

  // What the server has now (after our own save, or somebody else's that arrived over the live connection).
  const latest = useRef(saved);
  const dirtyRef = useRef(dirty);
  useLayoutEffect(() => {
    latest.current = saved;
    dirtyRef.current = dirty;
  });
  useEffect(() => {
    if (timeline.version <= latest.current.version) return;
    if (!dirtyRef.current) {
      setSaved(timeline);
      setHistory((h) => replacePresent(h, timeline.document));
      setConflict(null);
    } else if (!sameDocument(timeline.document, latest.current.document)) {
      setConflict({ theirs: timeline.version, how: "arrived" });
    } else {
      setSaved(timeline); // only a switch changed elsewhere
    }
  }, [timeline]);

  // A draft on this device while there are changes; gone once they're saved.
  useEffect(() => {
    if (!editable) return;
    if (!dirty) {
      if (!draft) dropDraft(id); // an earlier draft stays until the person says what to do with it
      return;
    }
    const timer = setTimeout(() => keepDraft(id, { version: saved.version, document: doc, at: Date.now() }), DRAFT_AFTER_MS);
    return () => clearTimeout(timer);
  }, [doc, dirty, draft, editable, id, saved.version]);

  const change = useCallback((next: TimelineDocument, key: string | null = null) => {
    setHistory((h) => commit(h, next, { key, now: Date.now() }));
    setDraft(null);
  }, []);
  const replace = useCallback((next: TimelineDocument) => setHistory((h) => replacePresent(h, next)), []);

  const took = useCallback(
    (detail: VizTimelineDetail, newNotes: TimelineNote[]) => {
      setSaved(detail);
      setHistory((h) => replacePresent(h, detail.document));
      setNotes(newNotes);
      setConflict(null);
      setError(null);
      rememberSaved(queryClient, detail);
    },
    [queryClient],
  );

  const save = useCallback(
    async (options: { over?: number } = {}) => {
      if (!editable || saving) return false;
      setSaving(true);
      try {
        const answer = await timelinesApi.update(id, { version: options.over ?? latest.current.version, document: doc });
        took(answer.timeline, answer.notes);
        dropDraft(id);
        return true;
      } catch (e) {
        const theirs = savedMeanwhile(e);
        if (theirs !== null) setConflict({ theirs, how: "refused" });
        else setError({ title: "Not saved", message: `${errorMessage(e)} Your changes are still here.` });
        return false;
      } finally {
        setSaving(false);
      }
    },
    [editable, saving, id, doc, took],
  );

  const saveAsCopy = useCallback(async () => {
    const trackId = latest.current.track?.id;
    if (!trackId) {
      setError({ title: "No copy made", message: "Choose the song first: a copy needs one." });
      return null;
    }
    setSaving(true);
    try {
      const name = `${doc.meta.name.slice(0, TIMELINE_LIMITS.name - 7).trim()} (copy)`;
      const answer = await timelinesApi.create({ track_id: trackId, document: { ...doc, meta: { ...doc.meta, name } }, enabled: false });
      rememberSaved(queryClient, answer.timeline);
      dropDraft(id);
      return answer.timeline;
    } catch (e) {
      setError({ title: "No copy made", message: errorMessage(e) });
      return null;
    } finally {
      setSaving(false);
    }
  }, [doc, id, queryClient]);

  const setMeta = useCallback(
    async (changes: Omit<TimelineChanges, "version" | "document">) => {
      try {
        const answer = await timelinesApi.update(id, { version: latest.current.version, ...changes });
        // The document stays as it is here: a switch doesn't touch unsaved changes.
        setSaved(answer.timeline);
        setNotes(answer.notes);
        rememberSaved(queryClient, answer.timeline);
        if (!dirtyRef.current) setHistory((h) => replacePresent(h, answer.timeline.document));
        return true;
      } catch (e) {
        const theirs = savedMeanwhile(e);
        if (theirs !== null) {
          // Somebody saved in between: ask what's there now, then the person can try again.
          const fresh = await timelinesApi.get(id).catch(() => null);
          if (fresh) {
            if (dirtyRef.current && !sameDocument(fresh.document, latest.current.document)) setConflict({ theirs: fresh.version, how: "arrived" });
            else setHistory((h) => (dirtyRef.current ? h : replacePresent(h, fresh.document)));
            setSaved(fresh);
            rememberSaved(queryClient, fresh);
          }
          setError({ title: "Not changed", message: "It was changed somewhere else meanwhile. Look, then try again." });
        } else setError({ title: "Not changed", message: errorMessage(e) });
        return false;
      }
    },
    [id, queryClient],
  );

  const takeTheirs = useCallback(() => {
    void timelinesApi
      .get(id)
      .then((fresh) => {
        setSaved(fresh);
        setHistory(createHistory(fresh.document));
        setConflict(null);
        dropDraft(id);
        rememberSaved(queryClient, fresh);
      })
      .catch((e: unknown) => setError({ title: "Couldn’t load that version", message: errorMessage(e) }));
  }, [id, queryClient]);

  const restoreDraft = useCallback(() => {
    if (!draft) return;
    setHistory((h) => commit(h, draft.document, { now: Date.now() }));
    if (draft.version !== latest.current.version) setConflict({ theirs: latest.current.version, how: "arrived" });
    setDraft(null);
  }, [draft]);

  const discardDraft = useCallback(() => {
    dropDraft(id);
    setDraft(null);
  }, [id]);

  return {
    doc,
    saved,
    change,
    replace,
    undo: () => setHistory(undo),
    redo: () => setHistory(redo),
    canUndo: canUndo(history),
    canRedo: canRedo(history),
    dirty,
    tooBig,
    saving,
    save,
    saveAsCopy,
    setMeta,
    takeTheirs,
    conflict,
    notes,
    error,
    clearError: () => setError(null),
    draft,
    restoreDraft,
    discardDraft,
  };
}
