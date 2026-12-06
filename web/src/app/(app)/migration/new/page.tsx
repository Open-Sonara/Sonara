"use client";

import { Suspense } from "react";
import { NewMigration } from "@/components/migration/wizard/new-migration";

/** Sonara Migration (Phase 38): New migration, the wizard (`?plan=` continues a draft). */
export default function Page() {
  return (
    <Suspense fallback={null}>
      <NewMigration />
    </Suspense>
  );
}
