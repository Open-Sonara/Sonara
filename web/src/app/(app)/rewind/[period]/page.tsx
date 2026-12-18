"use client";

import { useParams, useSearchParams } from "next/navigation";
import { RewindPeriodView } from "@/components/rewind/rewind-period";
import { RequirePermission } from "@/components/settings/settings-nav";
import { parseScopeKey, scopeKey } from "@/lib/rewind/rewind";

export default function Page() {
  const { period } = useParams<{ period: string }>();
  const key = decodeURIComponent(period);
  const scope = parseScopeKey(useSearchParams().get("about")); // one artist's or genre's part of the period
  return (
    <RequirePermission permission="library.stream">
      <RewindPeriodView key={`${key}|${scope ? scopeKey(scope.kind, scope.id) : ""}`} period={key} scope={scope} />
    </RequirePermission>
  );
}
