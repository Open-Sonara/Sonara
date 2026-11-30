"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { NewJobPage } from "@/components/storage/jobs";

export default function Page() {
  return (
    <RequirePermission permission="storage.manage">
      <NewJobPage kind="replication" />
    </RequirePermission>
  );
}
