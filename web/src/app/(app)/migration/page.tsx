"use client";

import { Suspense } from "react";
import { MigrationHome } from "@/components/migration/migration-home";

export default function Page() {
  return (
    <Suspense fallback={null}>
      <MigrationHome />
    </Suspense>
  );
}
