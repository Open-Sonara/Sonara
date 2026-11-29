"use client";

import { FlowSettingsPage } from "@/components/settings/flow-settings";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission={["flow.manage", "system.manage"]}>
      <FlowSettingsPage />
    </RequirePermission>
  );
}
