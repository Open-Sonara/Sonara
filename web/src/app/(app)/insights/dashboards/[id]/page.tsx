"use client";

import { useParams } from "next/navigation";
import { DashboardPage } from "@/components/insights/dashboards/dashboard-page";

/** Sonara Insights (Phase 43): one dashboard, to look at and to change. */
export default function Page() {
  const params = useParams<{ id: string }>();
  return <DashboardPage key={params.id} id={params.id} />;
}
