"use client";

import { Suspense } from "react";
import { FlowWorkflowsPage } from "@/components/flow/workflow-list";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <FlowWorkflowsPage />
    </Suspense>
  );
}
