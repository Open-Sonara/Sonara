"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { VersionsSettingsPage } from "@/components/versions/version-settings";

export default function Page() {
  return (
    <RequirePermission permission="metadata.edit">
      <VersionsSettingsPage />
    </RequirePermission>
  );
}
