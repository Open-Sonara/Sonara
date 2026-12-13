"use client";

import { Suspense } from "react";
import { EvolutionPage } from "@/components/timemachine/evolution/evolution-page";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): taste evolution. It reads `?periods=&dimensions=` with useSearchParams, which needs a Suspense boundary. */
export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton rows={3} />}>
      <EvolutionPage />
    </Suspense>
  );
}
