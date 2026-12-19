"use client";

/**
 * Sonara Insights (Phase 43): from a page that manages something to the Insights page with its numbers. Not there while
 * Insights is off, while that page isn't built, and for people who may not open it.
 */
import { ChartNoAxesColumn } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canOpenPage, INSIGHTS_PAGES, type InsightsPageKey } from "@/lib/insights/nav";
import { useStatisticsPlace } from "@/lib/insights/use-place";

export function InsightsLink({ page, label = "Insights", size = "sm" }: { page: InsightsPageKey; label?: string; size?: "sm" | "default" }) {
  const user = useCurrentUser();
  const on = useStatisticsPlace().label === "Insights";
  const to = INSIGHTS_PAGES.find((p) => p.key === page);
  if (!on || !to || !canOpenPage(user, page)) return null;
  return (
    <Button asChild variant="outline" size={size}>
      <Link href={to.href} aria-label={`${label}: ${to.label}`} data-testid={`insights-link-${page}`}>
        <ChartNoAxesColumn aria-hidden /> {label}
      </Link>
    </Button>
  );
}
