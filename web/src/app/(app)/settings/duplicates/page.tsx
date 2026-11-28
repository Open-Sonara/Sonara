"use client";

import { DuplicateSettingsPage } from "@/components/settings/recognition-settings";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="library.manage">
      <DuplicateSettingsPage />
    </RequirePermission>
  );
}
