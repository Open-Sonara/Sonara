"use client";

import { Suspense } from "react";
import { MemoriesPage } from "@/components/timemachine/memories/memories-page";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): memories. It reads `?write=&ref_kind=&ref_id=&tag=` with useSearchParams, which needs a Suspense boundary. */
export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton rows={3} />}>
      <MemoriesPage />
    </Suspense>
  );
}
