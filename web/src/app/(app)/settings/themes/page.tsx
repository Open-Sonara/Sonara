"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { ThemesAdminPage } from "@/components/settings/themes-admin";

export default function Page() {
  return (
    <RequirePermission permission="system.manage">
      <ThemesAdminPage />
    </RequirePermission>
  );
}
