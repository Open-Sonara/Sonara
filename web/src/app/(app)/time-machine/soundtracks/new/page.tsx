"use client";

import { Suspense } from "react";
import { MixGenerator } from "@/components/timemachine/soundtracks/generator";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): make a soundtrack. The page reads `?period=` (useSearchParams needs a Suspense boundary). */
export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton rows={4} />}>
      <MixGenerator />
    </Suspense>
  );
}
