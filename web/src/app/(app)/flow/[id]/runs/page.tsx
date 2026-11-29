"use client";

import { useParams } from "next/navigation";
import { Suspense } from "react";
import { WorkflowRunsPage } from "@/components/flow/run-history";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return (
    <Suspense fallback={null}>
      <WorkflowRunsPage key={id} workflowId={id} />
    </Suspense>
  );
}
