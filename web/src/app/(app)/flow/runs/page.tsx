"use client";

import { Suspense } from "react";
import { FlowRunsPage } from "@/components/flow/run-history";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <FlowRunsPage />
    </Suspense>
  );
}
