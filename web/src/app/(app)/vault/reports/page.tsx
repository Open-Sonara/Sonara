"use client";

import { Suspense } from "react";
import { ReportsPage } from "@/components/vault/reports";

/** Sonara Vault (Phase 40): reports, and one report with `?id=` (vault.manage). */
export default function Page() {
  return (
    <Suspense fallback={null}>
      <ReportsPage />
    </Suspense>
  );
}
