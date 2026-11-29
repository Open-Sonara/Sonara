"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { isApiError } from "@/lib/api/errors";
import { flowApi } from "@/lib/flow/api";
import type { FlowGraph, FlowValidation, FlowWorkflow } from "@/lib/flow/types";

export type SaveStatus = "saved" | "saving" | "error" | "conflict";

const DEBOUNCE_MS = 900;

/** The revision the server sent with a 409 (it sends the current draft), when it did. */
function conflictRevision(error: unknown): number | null {
  if (!isApiError(error) || !error.details) return null;
  const d = error.details as Record<string, unknown>;
  for (const key of ["revision", "draft_revision", "current_revision"]) if (typeof d[key] === "number") return d[key] as number;
  const draft = d.draft as Record<string, unknown> | undefined;
  if (draft && typeof draft.revision === "number") return draft.revision;
  return null;
}

/**
 * Automatic draft saving (contract §9: `PUT …/draft` with the revision it was based on). Changes are saved after a
 * short pause; one save runs at a time and the latest graph is sent next. A 409 means someone (or another tab) saved
 * a newer draft: saving stops until the person picks "Load the newer version" or "Keep mine".
 */
export function useAutosave({
  workflowId,
  graph,
  initialRevision,
  enabled,
  onValidation,
}: {
  workflowId: string;
  graph: FlowGraph;
  initialRevision: number;
  enabled: boolean;
  onValidation: (validation: FlowValidation) => void;
}) {
  const [savedGraph, setSavedGraph] = useState(graph);
  const [status, setStatus] = useState<SaveStatus>("saved");
  const [error, setError] = useState<unknown>(null);
  const revision = useRef(initialRevision);
  const latest = useRef(graph);
  const inflight = useRef<Promise<boolean> | null>(null);
  const conflict = useRef<unknown>(null);
  const onValidationRef = useRef(onValidation);
  const savedGraphRef = useRef(savedGraph);

  useEffect(() => {
    latest.current = graph;
    onValidationRef.current = onValidation;
    savedGraphRef.current = savedGraph;
  });

  const save = useCallback(
    async (force = false): Promise<boolean> => {
      if (inflight.current) await inflight.current;
      if (conflict.current && !force) return false;
      const sending = latest.current;
      const run = (async () => {
        setStatus("saving");
        try {
          const res = await flowApi.saveDraft(workflowId, sending, revision.current);
          revision.current = res.revision;
          conflict.current = null;
          setError(null);
          savedGraphRef.current = sending;
          setSavedGraph(sending);
          setStatus("saved");
          onValidationRef.current(res.validation);
          return true;
        } catch (e) {
          setError(e);
          if (isApiError(e) && e.status === 409) {
            conflict.current = e;
            setStatus("conflict");
          } else {
            setStatus("error");
          }
          return false;
        }
      })();
      inflight.current = run;
      const ok = await run;
      inflight.current = null;
      return ok;
    },
    [workflowId],
  );

  const dirty = graph !== savedGraph;

  useEffect(() => {
    if (!enabled || !dirty || status === "conflict" || status === "saving") return;
    const timer = window.setTimeout(() => void save(), status === "error" ? DEBOUNCE_MS * 5 : DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [enabled, dirty, graph, status, save]);

  /** Saves now (before publishing, testing, duplicating). True when the server has the current graph. */
  const flush = useCallback(async (): Promise<boolean> => {
    if (!enabled) return true;
    if (inflight.current) await inflight.current;
    if (latest.current === savedGraphRef.current && !conflict.current) return true;
    return save();
  }, [enabled, save]);

  /** "Keep mine": save over the newer draft, based on its revision. */
  const overwrite = useCallback(async (): Promise<boolean> => {
    let rev = conflictRevision(conflict.current);
    if (rev === null) rev = (await flowApi.get(workflowId)).draft_revision;
    revision.current = rev;
    conflict.current = null;
    return save(true);
  }, [save, workflowId]);

  /** "Load the newer version": the caller replaces the graph; this records it as saved at the server's revision. */
  const adopt = useCallback((workflow: FlowWorkflow, loaded: FlowGraph) => {
    revision.current = workflow.draft_revision;
    conflict.current = null;
    latest.current = loaded;
    savedGraphRef.current = loaded;
    setSavedGraph(loaded);
    setError(null);
    setStatus("saved");
  }, []);

  return { status, error, dirty, flush, retry: () => void save(), overwrite, adopt };
}
