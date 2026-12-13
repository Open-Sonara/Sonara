"use client";

import { Suspense, use } from "react";
import { EraDetail } from "@/components/timemachine/eras/era-detail";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): one listening era. It reads `?soundtrack=` with useSearchParams, which needs a Suspense boundary. */
export default function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return (
    <Suspense fallback={<ListSkeleton rows={4} />}>
      <EraDetail key={id} id={id} />
    </Suspense>
  );
}
