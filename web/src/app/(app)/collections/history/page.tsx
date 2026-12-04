"use client";

import { Suspense } from "react";
import { AcquisitionHistory } from "@/components/collections/acquisition-history";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <AcquisitionHistory />
    </Suspense>
  );
}
