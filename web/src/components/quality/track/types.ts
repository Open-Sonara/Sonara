/**
 * Sonara Quality (Phase 36): what every part of a recording's Quality section gets. Each part lives in its own file
 * and is owned by its builder; `quality-section.tsx` (QX) composes them and renders nothing for a part whose
 * `available` is false.
 */
import type { ComponentType } from "react";
import type { UUID } from "@/lib/api/types";

export interface QualityPartProps {
  trackId: UUID;
  title: string;
}

export interface QualityPart {
  /** False until the part's builder ships it: the section then leaves it out entirely (no placeholder). */
  available: boolean;
  /** The part's heading inside the section. */
  heading: string;
  Component: ComponentType<QualityPartProps>;
}
