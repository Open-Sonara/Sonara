"use client";

import { MaintenancePage } from "@/components/settings/backups-maintenance";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="system.manage">
      <MaintenancePage />
    </RequirePermission>
  );
}
