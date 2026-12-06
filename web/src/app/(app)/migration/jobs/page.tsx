"use client";

import { JobsList } from "@/components/migration/jobs";

/** Sonara Migration (Phase 38): migrations in progress. */
export default function Page() {
  return <JobsList mode="active" />;
}
