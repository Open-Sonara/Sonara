"use client";

import { RecognitionSettingsPage } from "@/components/settings/recognition-settings";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="metadata.edit">
      <RecognitionSettingsPage />
    </RequirePermission>
  );
}
