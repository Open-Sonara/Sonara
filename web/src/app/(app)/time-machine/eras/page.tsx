"use client";

import { Suspense } from "react";
import { ErasPage } from "@/components/timemachine/eras/eras-page";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): listening eras (the analysis, the eras and the person's changes). The page reads `?period=` from the Timeline's links (useSearchParams needs a Suspense boundary). */
export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton rows={4} />}>
      <ErasPage />
    </Suspense>
  );
}
