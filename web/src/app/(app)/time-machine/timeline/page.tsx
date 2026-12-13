"use client";

import { Suspense } from "react";
import { TimelinePage } from "@/components/timemachine/timeline/timeline-page";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): the Timeline. The page reads `?view=`, `?at=`, `?from=`, `?to=` and `?period=` (useSearchParams needs a Suspense boundary). */
export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton rows={4} />}>
      <TimelinePage />
    </Suspense>
  );
}
