"use client";

import { MetadataSettingsPage } from "@/components/settings/metadata-settings";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="metadata.edit">
      <MetadataSettingsPage />
    </RequirePermission>
  );
}
