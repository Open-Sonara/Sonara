"use client";

import { Suspense } from "react";
import { ExportsView } from "./exports-view";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <ExportsView />
    </Suspense>
  );
}
