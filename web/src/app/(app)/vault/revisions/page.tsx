"use client";

import { Suspense } from "react";
import { ListSkeleton } from "@/components/ui/states";
import { RevisionHistory } from "@/components/vault/recovery/revisions";

export default function Page() {
  // The page reads `?entity_type=&entity_id=` with useSearchParams, which needs a Suspense boundary.
  return (
    <Suspense fallback={<ListSkeleton rows={4} className="pt-2" />}>
      <RevisionHistory />
    </Suspense>
  );
}
