"use client";

import { ReviewDashboard } from "@/components/review/review-dashboard";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function ReviewPage() {
  return (
    <RequirePermission permission="metadata.edit">
      <ReviewDashboard />
    </RequirePermission>
  );
}
