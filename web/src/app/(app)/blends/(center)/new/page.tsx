"use client";

import { Suspense } from "react";
import { CreatePage } from "@/components/blend/create/create-page";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Blend (Phase 42): start a Blend (`?type=duo` chooses the type). */
export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton rows={3} />}>
      <CreatePage />
    </Suspense>
  );
}
