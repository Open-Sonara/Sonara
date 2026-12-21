"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { VisualizerServerSettingsPage } from "@/components/visualizer/settings/server-settings";

/** Sonara Visualizer (Phase 44): the server's settings. Your own are in the Visualizer's center. */
export default function Page() {
  return (
    <RequirePermission permission="system.manage">
      <VisualizerServerSettingsPage />
    </RequirePermission>
  );
}
