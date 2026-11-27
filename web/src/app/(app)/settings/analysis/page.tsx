"use client";

import { AnalysisSettingsPage } from "@/components/settings/analysis-settings";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="metadata.edit">
      <AnalysisSettingsPage />
    </RequirePermission>
  );
}
