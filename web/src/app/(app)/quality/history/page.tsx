"use client";

import { Suspense } from "react";
import { HistoryView } from "@/components/quality/experience/history-view";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <HistoryView />
    </Suspense>
  );
}
