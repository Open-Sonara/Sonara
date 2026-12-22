/**
 * Sonara Visualizer (Phase 44), U2: the one place where the center starts a preset in the player's view (U1 owns the
 * view and its one stage). Everything in the center that starts something calls `startPreset`; its body is the only line
 * that knows how U1's host opens a picture.
 *
 * Until the player's view is built (`built/u1.ts` `player`), nothing offers to start a preset: `canStartPresets()` is
 * false and clicking a card opens the preset instead. U1's host can also register itself with `provideStarter` while it
 * is mounted; then that is what runs.
 * Not desktop-synced; no `next/*` imports.
 */
import { vizBuilt } from "../nav";
import type { UUID } from "@/lib/api/types";
import type { PresetRef } from "../types";

/** Opens the player's view with this preset, chosen by the person (`deliberate`). Resolves once it's decided. */
export type PresetStarter = (ref: PresetRef) => void | Promise<void>;
/** Opens the player's view playing this collection ("Play now"): its first preset, then its order. */
export type CollectionStarter = (id: UUID) => void | Promise<void>;

let starter: PresetStarter | null = null;
let collectionStarter: CollectionStarter | null = null;
const listeners = new Set<() => void>();

function changed() {
  for (const listener of listeners) listener();
}

/** U1's host while it's there (a collection too, when it can play one); returns how to take it back. */
export function provideStarter(start: PresetStarter, collection?: CollectionStarter): () => void {
  starter = start;
  collectionStarter = collection ?? null;
  changed();
  return () => {
    if (starter === start) {
      starter = null;
      collectionStarter = null;
    }
    changed();
  };
}

export function onStarterChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Whether a preset can be started from here: the player's view is built and listening. */
export function canStartPresets(): boolean {
  return vizBuilt("player") && starter !== null;
}

/** Starts a preset in the player's view. False when there is nothing to start it in. */
export async function startPreset(ref: PresetRef): Promise<boolean> {
  if (!canStartPresets() || !starter) return false;
  await starter(ref);
  return true;
}

/** Whether a collection can be played from here ("Play now"). */
export function canStartCollections(): boolean {
  return vizBuilt("player") && collectionStarter !== null;
}

/** Plays a collection in the player's view. False when there is nothing to play it in. */
export async function startCollection(id: UUID): Promise<boolean> {
  if (!canStartCollections() || !collectionStarter) return false;
  await collectionStarter(id);
  return true;
}
