"use client";

import { useBlend } from "@/components/blend/blend-shell";
import { EvolutionPage } from "@/components/blend/history/evolution-page";

/** Sonara Blend (Phase 42): how the Blend changed since it was made. */
export default function Page() {
  return <EvolutionPage blend={useBlend()} />;
}
