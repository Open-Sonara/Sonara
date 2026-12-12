"use client";

import { Suspense } from "react";
import { OperationsPage } from "@/components/vault/operations";

/** Sonara Vault (Phase 40): protected operations, and one with `?id=` (vault.use; everyone's with vault.restore). */
export default function Page() {
  return (
    <Suspense fallback={null}>
      <OperationsPage />
    </Suspense>
  );
}
