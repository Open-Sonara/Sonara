"use client";

/** Sonara Insights (Phase 43): what the two pages about discovering music share. */
import { useSearchParams } from "next/navigation";
import type { ReactNode } from "react";
import { PageIntro } from "@/components/settings/settings-section";
import { keepPeriod } from "@/lib/insights/period";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { NoHistory } from "../parts";
import { InsightsToolbar } from "../toolbar";
import type { InsightsView } from "../use-view";
import { PageTabs } from "../w2/parts";

const VIEWS = [
  { key: "new", label: "New to you", href: "/insights/discovery" },
  { key: "recommendations", label: "Recommendations", href: "/insights/discovery/recommendations" },
] as const;

export function DiscoveryFrame({ current, description, view, actions, children }: { current: (typeof VIEWS)[number]["key"]; description: string; view: InsightsView; actions?: ReactNode; children: ReactNode }) {
  const status = useInsightsStatus().data;
  const kept = keepPeriod(useSearchParams());
  if (status && status.history.first_day === null) return <NoHistory status={status} />;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid={`insights-discovery-${current}`}>
      <PageIntro title="Discovery" description={description} actions={actions} />
      <PageTabs label="Discovery" current={current} tabs={VIEWS.map((v) => ({ ...v, href: `${v.href}${kept}` }))} />
      <InsightsToolbar view={view} filters={false} />
      {children}
    </div>
  );
}
