"use client";

import { useParams } from "next/navigation";
import { RunReport } from "@/components/inbox/run-report";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return (
    <RequirePermission permission="library.manage">
      <RunReport key={id} runId={id} />
    </RequirePermission>
  );
}
