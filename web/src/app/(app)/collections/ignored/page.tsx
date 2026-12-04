"use client";

import { Suspense } from "react";
import { MissingRecordings } from "@/components/collections/missing-recordings";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <MissingRecordings ignored />
    </Suspense>
  );
}
