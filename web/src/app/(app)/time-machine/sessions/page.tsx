"use client";

import { Suspense } from "react";
import { SessionsPage } from "@/components/timemachine/sessions/sessions-page";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): listening sessions. The page reads `?from=`, `?to=` and `?gap=` (useSearchParams needs a Suspense boundary). */
export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton rows={4} />}>
      <SessionsPage />
    </Suspense>
  );
}
