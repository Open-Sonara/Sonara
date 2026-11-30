"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { IntegrityPage } from "@/components/storage/integrity-page";

export default function Page() {
  return (
    <RequirePermission permission="storage.manage">
      <IntegrityPage />
    </RequirePermission>
  );
}
