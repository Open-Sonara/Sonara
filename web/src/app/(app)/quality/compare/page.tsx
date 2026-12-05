"use client";

import { Suspense } from "react";
import { CompareView } from "@/components/quality/experience/compare-view";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <CompareView />
    </Suspense>
  );
}
