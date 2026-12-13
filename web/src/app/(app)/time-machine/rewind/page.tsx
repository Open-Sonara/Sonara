"use client";

import { Suspense } from "react";
import { HistoricalRewind } from "@/components/timemachine/rewind/historical-rewind-page";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): a Rewind for any period, and your saved ones. The page reads `?period=` (useSearchParams needs a Suspense boundary). */
export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton rows={4} />}>
      <HistoricalRewind />
    </Suspense>
  );
}
