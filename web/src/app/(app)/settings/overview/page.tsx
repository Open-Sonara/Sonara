"use client";

import { AdminOverviewPage } from "@/components/settings/admin-overview";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="system.view">
      <AdminOverviewPage />
    </RequirePermission>
  );
}
