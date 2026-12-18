/**
 * Sonara Insights (Phase 43, 58.35): dashboards while somebody changes them. A draft stays when they go to another page of
 * Sonara and come back; it's saved only when they say so, with the version it was made from, so nobody else's change is
 * overwritten by accident.
 * Not desktop-synced; no `next/*` imports.
 */
import { create } from "zustand";
import { sameConfig } from "./dashboard";
import type { Dashboard, DashboardConfig } from "./types";

const STEPS = 50;

export interface Draft {
  /** The saved version it was made from. */
  version: number;
  start: DashboardConfig;
  config: DashboardConfig;
  /** What it was before each change, the latest last. */
  past: DashboardConfig[];
}

interface Drafts {
  drafts: Readonly<Record<string, Draft>>;
  begin: (dashboard: Pick<Dashboard, "id" | "version" | "config">) => void;
  change: (id: string, change: (config: DashboardConfig) => DashboardConfig) => void;
  undo: (id: string) => void;
  drop: (id: string) => void;
  /** Keep the changes, but over a newer saved version. */
  rebase: (dashboard: Pick<Dashboard, "id" | "version" | "config">) => void;
}

export const useDrafts = create<Drafts>((set) => {
  const edit = (id: string, next: (draft: Draft) => Draft) =>
    set(({ drafts }) => {
      const draft = drafts[id];
      if (!draft) return {};
      const changed = next(draft);
      return changed === draft ? {} : { drafts: { ...drafts, [id]: changed } };
    });
  return {
    drafts: {},
    begin: ({ id, version, config }) => set(({ drafts }) => (drafts[id] ? {} : { drafts: { ...drafts, [id]: { version, start: config, config, past: [] } } })),
    change: (id, change) =>
      edit(id, (d) => {
        const config = change(d.config);
        return config === d.config || sameConfig(config, d.config) ? d : { ...d, config, past: [...d.past, d.config].slice(-STEPS) };
      }),
    undo: (id) => edit(id, (d) => (d.past.length ? { ...d, config: d.past.at(-1)!, past: d.past.slice(0, -1) } : d)),
    drop: (id) =>
      set(({ drafts }) => ({ drafts: Object.fromEntries(Object.entries(drafts).filter(([key]) => key !== id)) })),
    rebase: ({ id, version, config }) => edit(id, (d) => ({ ...d, version, start: config })),
  };
});

export const draftChanged = (draft: Draft | undefined): boolean => draft !== undefined && !sameConfig(draft.config, draft.start);
