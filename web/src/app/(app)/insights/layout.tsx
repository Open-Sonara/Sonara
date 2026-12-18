import { type ReactNode, Suspense } from "react";
import { InsightsCenterShell } from "@/components/insights/center-shell";

/** Sonara Insights (Phase 43): the center's frame. The period is in the address, which is only known in the browser. */
export default function InsightsLayout({ children }: { children: ReactNode }) {
  return (
    <Suspense>
      <InsightsCenterShell>{children}</InsightsCenterShell>
    </Suspense>
  );
}
