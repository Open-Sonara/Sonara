"use client";

/** Sonara Visualizer (Phase 44), editor: what every part of the editor shares. */
import { createContext, useContext } from "react";
import type { StageProblem } from "@/lib/visualizer/render/types";
import type { Doc } from "@/lib/viz-app/editor/edit";
import type { Placed } from "@/lib/viz-app/editor/fields";
import type { Change } from "./use-editor";
import type { LiveFeed } from "./use-stage";

/** What is chosen in the layers tab: a layer's id, or "scene" for the whole picture. */
export type Selection = string | null;

export interface EditorContextValue {
  doc: Doc;
  change(fn: Change, key?: string): void;
  replace(fn: Change): void;
  /** What the server refused at the last save, placed. */
  refused: Placed[] | null;
  /** What the preview found (code that doesn't compile, layers left out). */
  problems: readonly StageProblem[];
  feed: LiveFeed;
  selected: Selection;
  select(id: Selection): void;
  /** The connection editor for a path is open. */
  reacting: string | null;
  react(path: string | null): void;
  /** Pictures can be uploaded here (not for demo guests). */
  uploads: boolean;
  /** Imported code waits for "Run" before the preview runs it. */
  codeWaits: boolean;
  runCode(): void;
  /** Wider than a phone: everything can be edited. */
  wide: boolean;
  /** Ids of the controls that change the picture as the preview draws it now (`stage.controls`); null before it runs. */
  drawnControls: readonly string[] | null;
}

export const EditorContext = createContext<EditorContextValue | null>(null);

export function useEditor(): EditorContextValue {
  const value = useContext(EditorContext);
  if (!value) throw new Error("useEditor outside the preset editor");
  return value;
}
