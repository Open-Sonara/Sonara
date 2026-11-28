"use client";

import { useParams } from "next/navigation";
import { RewindPeriodView } from "@/components/rewind/rewind-period";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  const { period } = useParams<{ period: string }>();
  const key = decodeURIComponent(period);
  return (
    <RequirePermission permission="library.stream">
      <RewindPeriodView key={key} period={key} />
    </RequirePermission>
  );
}
