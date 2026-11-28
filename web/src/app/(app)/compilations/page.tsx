"use client";

import { Suspense } from "react";
import { CompilationsPage } from "@/components/compilations/compilations-page";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="imports.create">
      <Suspense fallback={null}>
        <CompilationsPage />
      </Suspense>
    </RequirePermission>
  );
}
