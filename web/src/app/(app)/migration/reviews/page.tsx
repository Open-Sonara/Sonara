"use client";

import { Suspense } from "react";
import { ReviewQueue } from "@/components/migration/reviews";

/** Sonara Migration (Phase 38): the review queue (`?kind=`, `?job_id=`). */
export default function Page() {
  return (
    <Suspense fallback={null}>
      <ReviewQueue />
    </Suspense>
  );
}
