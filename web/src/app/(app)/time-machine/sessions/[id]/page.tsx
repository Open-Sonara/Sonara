"use client";

import { useParams } from "next/navigation";
import { Suspense } from "react";
import { SessionDetailPage } from "@/components/timemachine/sessions/session-detail";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Time Machine (Phase 41): one reconstructed listening session. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return (
    <Suspense fallback={<ListSkeleton rows={4} />}>
      <SessionDetailPage key={id} id={id} />
    </Suspense>
  );
}
