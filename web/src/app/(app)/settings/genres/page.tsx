"use client";

import { Suspense } from "react";
import { GenresManager } from "@/components/settings/genres-manager";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="metadata.edit">
      <Suspense fallback={null}>
        <GenresManager />
      </Suspense>
    </RequirePermission>
  );
}
