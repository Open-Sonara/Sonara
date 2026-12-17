"use client";

/**
 * Sonara Blend (Phase 42): renders the entries of a slot (`./types.ts`) from all three builders' files, by `order`, each
 * in an error boundary of its own. `<BlendSlots kind="OVERVIEW" blend={blend} />` renders its entries straight into the
 * page's own layout (no wrapper), so a page decides spacing.
 */
import { Component, type ReactNode } from "react";
import type { BlendDetail } from "@/lib/blend/types";
import type { BlendSlot, BlendSlotFile, BlendSlotKind } from "./types";
import * as W1 from "./w1";
import * as W2 from "./w2";
import * as W3 from "./w3";

/** Every builder's files, in the order ties keep. */
export const SLOT_FILES: readonly BlendSlotFile[] = [W1, W2, W3];

/** The entries of one slot from these files, by `order` (ties: W1, then W2, then W3, each in its own order). */
export function slotEntries(kind: BlendSlotKind, files: readonly BlendSlotFile[] = SLOT_FILES): BlendSlot[] {
  return files
    .flatMap((file) => file[kind])
    .map((slot, index) => ({ slot, index }))
    .sort((a, b) => a.slot.order - b.slot.order || a.index - b.index)
    .map(({ slot }) => slot);
}

/** The entries to show for this Blend: `show` decides; one whose `show` throws is left out. */
export function visibleSlots(slots: readonly BlendSlot[], blend: BlendDetail): BlendSlot[] {
  return slots.filter((slot) => {
    if (!slot.show) return true;
    try {
      return slot.show(blend);
    } catch (error) {
      console.error(`Blend slot "${slot.key}" failed to decide whether to show`, error);
      return false;
    }
  });
}

/** Leaves out an entry that throws (React reports the error) instead of taking the page with it. */
class SlotBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    return this.state.failed ? null : this.props.children;
  }
}

export interface BlendSlotsProps {
  kind: BlendSlotKind;
  blend: BlendDetail;
  /** Other entries instead of the builders' (tests). */
  slots?: readonly BlendSlot[];
}

export function BlendSlots({ kind, blend, slots }: BlendSlotsProps) {
  const entries = visibleSlots(slots ?? slotEntries(kind), blend);
  return (
    <>
      {entries.map(({ key, Component: Entry }) => (
        <SlotBoundary key={key}>
          <Entry blend={blend} />
        </SlotBoundary>
      ))}
    </>
  );
}
