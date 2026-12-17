"use client";

import { useBlend } from "@/components/blend/blend-shell";
import { StatisticsPage } from "@/components/blend/history/statistics-page";

/** Sonara Blend (Phase 42): the Blend's numbers for a period. */
export default function Page() {
  return <StatisticsPage blend={useBlend()} />;
}
