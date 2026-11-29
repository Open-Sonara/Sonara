"use client";

import { useParams } from "next/navigation";
import { FlowRunPage } from "@/components/flow/run-detail";

export default function Page() {
  const { runId } = useParams<{ runId: string }>();
  return <FlowRunPage key={runId} runId={runId} />;
}
