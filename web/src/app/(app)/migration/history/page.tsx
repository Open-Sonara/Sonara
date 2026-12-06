"use client";

import { JobsList } from "@/components/migration/jobs";

/** Sonara Migration (Phase 38): finished migrations. */
export default function Page() {
  return <JobsList mode="history" />;
}
