"use client";

import { Suspense } from "react";
import { FlowApprovalsPage } from "@/components/flow/approvals";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <FlowApprovalsPage />
    </Suspense>
  );
}
