"use client";

import { Suspense } from "react";
import { ListSkeleton } from "@/components/ui/states";
import { Explorer } from "@/components/vault/recovery/explorer";

export default function Page() {
  // The page reads `?point=`, `?from=&to=` and `?since=&until=` with useSearchParams, which needs a Suspense boundary.
  return (
    <Suspense fallback={<ListSkeleton rows={4} className="pt-2" />}>
      <Explorer />
    </Suspense>
  );
}
