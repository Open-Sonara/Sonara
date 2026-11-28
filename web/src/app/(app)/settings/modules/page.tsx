"use client";

import { Suspense } from "react";
import { ModulesPage } from "@/components/modules/module-admin";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="system.manage">
      <Suspense fallback={null}>
        <ModulesPage />
      </Suspense>
    </RequirePermission>
  );
}
