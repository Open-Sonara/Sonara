"use client";

import { useBlend } from "@/components/blend/blend-shell";
import { CompatibilityPage } from "@/components/blend/compatibility/compatibility-page";

/** Sonara Blend (Phase 42): musical compatibility and what the tastes have in common. */
export default function Page() {
  return <CompatibilityPage blend={useBlend()} />;
}
