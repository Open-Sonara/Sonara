"use client";

import { InboxSettingsPage } from "@/components/settings/inbox-settings";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="library.manage">
      <InboxSettingsPage />
    </RequirePermission>
  );
}
