"use client";

import { ModulesPage } from "@/components/modules/module-admin";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="system.manage">
      <ModulesPage />
    </RequirePermission>
  );
}
