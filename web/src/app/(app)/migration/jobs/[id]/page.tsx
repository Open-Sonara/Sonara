"use client";

import { useParams } from "next/navigation";
import { JobDetail } from "@/components/migration/job-detail";

/** Sonara Migration (Phase 38): one migration: preview, approval, progress and results. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <JobDetail key={id} id={id} />;
}
