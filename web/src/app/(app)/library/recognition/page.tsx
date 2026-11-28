"use client";

import { Suspense } from "react";
import { RecognitionDashboard } from "@/components/library/recognition-dashboard";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function RecognitionPage() {
  return (
    <RequirePermission permission="metadata.edit">
      <Suspense fallback={null}>
        <RecognitionDashboard />
      </Suspense>
    </RequirePermission>
  );
}
