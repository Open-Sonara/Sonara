/**
 * Sonara Blend (Phase 42): slots, so the three web builders can add to each other's pages without editing them. Each
 * builder keeps its entries in its own file (`w1.tsx`, `w2.tsx`, `w3.tsx`), as three lists:
 *
 *   OVERVIEW   panels of a Blend's Overview (`/blends/[id]`, W1's page)
 *   SETTINGS   sections of a Blend's Settings (`/blends/[id]/settings`, W1's page): W2's artwork and "try the rules",
 *              W3's modules
 *   MINE       sections of "My privacy" (`/blends/[id]/privacy`, W1's page): W3's notifications
 *
 * A page renders `[...W1, ...W2, ...W3]` of its list by `order` (ties keep that order) through `<BlendSlots>`
 * (`./slots.tsx`), each entry in an error boundary of its own: one that throws, or whose `show` throws, is left out and
 * the rest of the page stays. An entry renders nothing when it has nothing to show (or says so with `show`). Keys are
 * unique across the three files. Orders in use are in each file's comment; leave gaps.
 */
import type { ComponentType } from "react";
import type { BlendDetail } from "@/lib/blend/types";

export type BlendSlotKind = "OVERVIEW" | "SETTINGS" | "MINE";

/** What an entry gets: the Blend as the person asking sees it (the same as `useBlend()`). */
export interface BlendSlotProps {
  blend: BlendDetail;
}

export interface BlendSlot {
  /** Unique across W1, W2 and W3 (`"compatibility-sentence"`). */
  key: string;
  /** Where it goes: lower first. */
  order: number;
  /** Whether there's anything to show for this person in this Blend (left out: always). */
  show?: (blend: BlendDetail) => boolean;
  Component: ComponentType<BlendSlotProps>;
}

/** One builder's entries. */
export interface BlendSlotFile {
  OVERVIEW: readonly BlendSlot[];
  SETTINGS: readonly BlendSlot[];
  MINE: readonly BlendSlot[];
}
