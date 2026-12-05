"use client";

import { Suspense } from "react";
import { SuspectedPage } from "@/components/quality/analysis/suspected-page";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <SuspectedPage />
    </Suspense>
  );
}
