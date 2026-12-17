"use client";

/**
 * Sonara Blend (Phase 42): `/blends/[id]`, the overview of a Blend: the `OVERVIEW` entries of the three web builders
 * (`components/blend/slots/`), by their order. The foundation's first version (what it is, what runs or went wrong, the
 * facts, the way back into Your Library) is W1's entries in `slots/w1.tsx`; W1 owns this page.
 */
import { BlendSlots } from "./slots/slots";
import { useBlend } from "./blend-shell";

export function BlendOverview() {
  const blend = useBlend();
  return (
    <section className="grid gap-5" aria-label="Overview" data-testid="blend-overview">
      <BlendSlots kind="OVERVIEW" blend={blend} />
    </section>
  );
}
