"use client";

import { Suspense } from "react";
import { DuplicatesManager } from "@/components/library/duplicates-manager";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function DuplicatesPage() {
  return (
    <RequirePermission permission="library.manage">
      <Suspense fallback={null}>
        <DuplicatesManager />
      </Suspense>
    </RequirePermission>
  );
}
