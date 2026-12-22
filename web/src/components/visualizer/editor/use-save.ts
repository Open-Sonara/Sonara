"use client";

/**
 * Sonara Visualizer (Phase 44), editor: saving. One's own preset is saved in place (with the version it was opened at, so
 * nobody's work is written over); somebody else's, or a built-in one, becomes one's own copy; a new one is created. After
 * a save the preview's picture becomes the preset's still (without the cover, titles, video or lyrics, which are the
 * person's), at most once a minute.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { Stage } from "@/lib/visualizer/render/stage";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { conflictReason, editorApi, refusedFields } from "@/lib/viz-app/editor/api";
import { writeDraft } from "@/lib/viz-app/editor/draft";
import { placeAll, type Placed } from "@/lib/viz-app/editor/fields";
import { vizKeys } from "@/lib/viz-app/keys";
import type { PresetNote, PresetRef, PresetSaved, VizPresetDetail } from "@/lib/viz-app/types";
import { newerVersion } from "@/lib/viz-app/api";
import { same, type EditorState } from "./use-editor";

const STILL_EVERY_MS = 60_000;

export type SaveProblem =
  | { kind: "conflict"; current: number | null }
  | { kind: "refused"; placed: Placed[]; message: string }
  | { kind: "message"; message: string };

/** Asset references (`asset:<id>`) by where they stand in a document. */
function assetsAt(value: unknown, at = "", out = new Map<string, string>()): Map<string, string> {
  if (typeof value === "string") {
    if (value.startsWith("asset:")) out.set(at, value);
  } else if (Array.isArray(value)) value.forEach((v, i) => assetsAt(v, `${at}.${i}`, out));
  else if (value && typeof value === "object") for (const [k, v] of Object.entries(value)) assetsAt(v, `${at}.${k}`, out);
  return out;
}

/** A copy has its own pictures: the edited document is written with the copy's references where the original had others. */
export function withCopiedAssets(edited: PresetDocument, original: PresetDocument, copy: PresetDocument): PresetDocument {
  const before = assetsAt(original);
  const after = assetsAt(copy);
  const moves = new Map<string, string>();
  for (const [at, ref] of before) {
    const next = after.get(at);
    if (next && next !== ref) moves.set(ref, next);
  }
  if (!moves.size) return edited;
  return JSON.parse(JSON.stringify(edited), (_, v: unknown) => (typeof v === "string" && moves.has(v) ? moves.get(v) : v)) as PresetDocument;
}

export function saveProblem(error: unknown, doc: PresetDocument): SaveProblem {
  const reason = conflictReason(error);
  if (reason === "version") return { kind: "conflict", current: newerVersion(error) };
  const fields = refusedFields(error);
  if (Object.keys(fields).length) {
    const placed = placeAll(fields, doc);
    const count = placed.reduce((n, p) => n + p.messages.length, 0);
    return { kind: "refused", placed, message: count === 1 ? "One thing keeps it from being saved; it's marked." : `${count} things keep it from being saved; they're marked.` };
  }
  if (isApiError(error) && error.status === 413) return { kind: "message", message: "The preset is too large to save. Take out a picture or some code." };
  if (reason === "limit") return { kind: "message", message: errorMessage(error, "You have as many presets as this server keeps. Delete one first.") };
  return { kind: "message", message: errorMessage(error, "The preset couldn't be saved.") };
}

interface Options {
  /** Where it is saved: its reference, or null for a new one. */
  ref: PresetRef | null;
  /** The person may write it in place. */
  mine: boolean;
  user: string;
  state: EditorState;
  /** The preset as the server sent it when the editor opened (the original of a copy). */
  original: VizPresetDetail | null;
  stage: Stage | null;
  /** A new reference (after a copy or the first save): the page goes there. */
  moved(ref: PresetRef): void;
}

export function useSavePreset({ ref, mine, user, state, original, stage, moved }: Options) {
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<SaveProblem | null>(null);
  const [notes, setNotes] = useState<PresetNote[]>([]);
  const [still, setStill] = useState<"none" | "made" | "skipped" | "failed">("none");
  const lastStill = useRef(0);
  const latest = useRef(state);
  useEffect(() => {
    latest.current = state;
  });

  const remember = useCallback(
    (saved: PresetSaved) => {
      queryClient.setQueryData(vizKeys.preset(saved.preset.ref), saved.preset);
      void queryClient.invalidateQueries({ queryKey: vizKeys.presets, refetchType: "none" });
    },
    [queryClient],
  );

  /** The still picture of the preview, for the preset's card. Failing doesn't fail the save. */
  const makeStill = useCallback(
    async (target: PresetRef, version: number): Promise<number | null> => {
      if (!stage || stage.status.lite || stage.status.state !== "running") {
        setStill("skipped");
        return null;
      }
      if (Date.now() - lastStill.current < STILL_EVERY_MS) return null;
      try {
        const picture = await stage.capture({ width: 640, height: 360, without: ["artwork", "text", "video", "lyrics"] });
        const image = await editorApi.upload(picture, "preview", "still.png");
        const saved = await editorApi.save(target, { version, preview_image_id: image.id });
        lastStill.current = Date.now();
        remember(saved);
        setStill("made");
        return saved.preset.version;
      } catch {
        setStill("failed");
        return null;
      }
    },
    [stage, remember],
  );

  const settle = useCallback(
    (sent: PresetDocument, saved: PresetSaved) => {
      remember(saved);
      setNotes(saved.notes);
      setProblem(null);
      // What the server keeps replaces what is here when nothing changed while it was saving.
      latest.current.took(saved.preset.document, saved.preset.version, same(sent, latest.current.doc));
    },
    [remember],
  );

  /** A copy of somebody else's preset (or a built-in one), with what was edited here. */
  const saveCopy = useCallback(
    async (name?: string) => {
      if (!ref) return;
      const sent = state.doc;
      setBusy(true);
      setProblem(null);
      let copyRef: PresetRef | null = null;
      try {
        const made = await editorApi.copy(ref, name?.trim() || undefined);
        copyRef = made.preset.ref;
        const base = original?.document ?? sent;
        const edited = withCopiedAssets(sent, base, made.preset.document);
        // The copy's name and author ("… (copy)", the person) unless the person gave their own in the editor.
        const own = made.preset.document.meta;
        const named = edited.meta.name.trim() !== "" && edited.meta.name !== base.meta.name;
        const authored = edited.meta.author !== base.meta.author;
        const document: PresetDocument = { ...edited, meta: { ...edited.meta, name: named ? edited.meta.name : own.name, author: authored ? edited.meta.author : own.author, based_on: own.based_on } };
        const saved = same(document, made.preset.document) ? made : await editorApi.save(made.preset.ref, { version: made.preset.version, document });
        remember(saved);
        await makeStill(saved.preset.ref, saved.preset.version);
        state.dropLocal();
        moved(saved.preset.ref);
      } catch (error) {
        if (copyRef) {
          // The copy is there but what was edited wasn't taken: it waits there as a draft.
          writeDraft(user, copyRef, { version: 1, at: Date.now(), doc: sent });
          state.dropLocal();
          moved(copyRef);
        }
        setProblem(saveProblem(error, sent));
      } finally {
        setBusy(false);
      }
    },
    [ref, state, original, remember, makeStill, moved, user],
  );

  const save = useCallback(async () => {
    const sent = state.doc;
    if (ref && !mine) return saveCopy();
    setBusy(true);
    setProblem(null);
    try {
      if (!ref) {
        const saved = await editorApi.create(sent);
        remember(saved);
        await makeStill(saved.preset.ref, saved.preset.version);
        state.dropLocal();
        moved(saved.preset.ref);
        return;
      }
      const saved = await editorApi.save(ref, { version: state.version, document: sent });
      settle(sent, saved);
      const after = await makeStill(ref, saved.preset.version);
      if (after !== null) state.took(saved.preset.document, after, false);
    } catch (error) {
      const found = saveProblem(error, sent);
      if (found.kind === "message" && conflictReason(error) === "not_yours") return saveCopy();
      setProblem(found);
    } finally {
      setBusy(false);
    }
  }, [ref, mine, state, remember, makeStill, moved, settle, saveCopy]);

  return { save, saveCopy, busy, problem, clearProblem: () => setProblem(null), notes, clearNotes: () => setNotes([]), still };
}
