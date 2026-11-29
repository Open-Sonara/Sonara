"use client";

import { Suspense } from "react";
import { NewWorkflow } from "@/components/flow/editor/new-workflow";

/** Sonara Flow: create a workflow with the rule builder, on a blank canvas, or from a template. */
export default function NewFlowPage() {
  return (
    <Suspense fallback={null}>
      <NewWorkflow />
    </Suspense>
  );
}
