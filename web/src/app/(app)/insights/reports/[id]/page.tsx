"use client";

import { useParams } from "next/navigation";
import { ReportPage } from "@/components/insights/reports/report-page";

/** Sonara Insights (Phase 43): one report, its settings and what was made of it. */
export default function Page() {
  const params = useParams<{ id: string }>();
  return <ReportPage key={params.id} id={params.id} />;
}
