"use client";

import { Suspense } from "react";
import { StatsOrInsights } from "@/components/insights/stats-redirect";
import { StatsView } from "@/components/stats/stats-view";

export default function StatsPage() {
  return (
    <Suspense>
      {/* Phase 43: Insights takes over once its overview shows everything this page does. */}
      <StatsOrInsights>
        <StatsView />
      </StatsOrInsights>
    </Suspense>
  );
}
