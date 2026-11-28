"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { VersionReview } from "@/components/versions/version-pages";

export default function Page() {
  return (
    <RequirePermission permission="metadata.edit">
      <VersionReview />
    </RequirePermission>
  );
}
