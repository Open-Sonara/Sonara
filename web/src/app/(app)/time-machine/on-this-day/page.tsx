"use client";

import { Suspense } from "react";
import { OnThisDayPage } from "@/components/timemachine/on-this-day/on-this-day-page";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): On This Day. The page reads `?date=` and `?window=` (useSearchParams needs a Suspense boundary). */
export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton rows={4} />}>
      <OnThisDayPage />
    </Suspense>
  );
}
