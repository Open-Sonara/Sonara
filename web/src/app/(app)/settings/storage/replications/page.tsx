"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { JobListPage } from "@/components/storage/jobs";

export default function Page() {
  return (
    <RequirePermission permission="storage.manage">
      <JobListPage kind="replication" />
    </RequirePermission>
  );
}
