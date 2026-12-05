"use client";

import { Suspense } from "react";
import { QualityHome } from "@/components/quality/quality-home";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <QualityHome />
    </Suspense>
  );
}
