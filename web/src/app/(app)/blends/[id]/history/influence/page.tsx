"use client";

import { useBlend } from "@/components/blend/blend-shell";
import { InfluencePage } from "@/components/blend/history/influence-page";

/** Sonara Blend (Phase 42): what people found through each other. */
export default function Page() {
  return <InfluencePage blend={useBlend()} />;
}
