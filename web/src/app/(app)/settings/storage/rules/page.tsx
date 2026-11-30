"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { RulesPage } from "@/components/storage/rules-page";

export default function Page() {
  return (
    <RequirePermission permission="storage.manage">
      <RulesPage />
    </RequirePermission>
  );
}
