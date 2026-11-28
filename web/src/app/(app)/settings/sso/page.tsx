"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { SsoSettingsPage } from "@/components/settings/sso-settings";

export default function Page() {
  return (
    <RequirePermission permission="system.manage">
      <SsoSettingsPage />
    </RequirePermission>
  );
}
