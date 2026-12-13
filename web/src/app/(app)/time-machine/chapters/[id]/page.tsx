"use client";

import { Suspense, use } from "react";
import { ChapterDetail } from "@/components/timemachine/chapters/chapter-detail";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): one life chapter. It reads `?soundtrack=` with useSearchParams, which needs a Suspense boundary. */
export default function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return (
    <Suspense fallback={<ListSkeleton rows={4} />}>
      <ChapterDetail key={id} id={id} />
    </Suspense>
  );
}
