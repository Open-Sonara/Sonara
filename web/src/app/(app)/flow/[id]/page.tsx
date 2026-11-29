"use client";

import { use } from "react";
import { FlowEditorPage } from "@/components/flow/editor/flow-editor";

/** Sonara Flow: the workflow editor (canvas, configuration panel, test runs). */
export default function FlowWorkflowPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <FlowEditorPage key={id} id={id} />;
}
