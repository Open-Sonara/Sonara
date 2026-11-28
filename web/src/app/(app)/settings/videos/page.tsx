"use client";

import { VideoSettingsPage } from "@/components/settings/video-settings";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="library.stream">
      <VideoSettingsPage />
    </RequirePermission>
  );
}
