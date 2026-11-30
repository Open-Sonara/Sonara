"use client";

import { useParams } from "next/navigation";
import { RequirePermission } from "@/components/settings/settings-nav";
import { JobDetailPage } from "@/components/storage/jobs";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return (
    <RequirePermission permission="storage.manage">
      <JobDetailPage key={id} kind="replication" id={id} />
    </RequirePermission>
  );
}
