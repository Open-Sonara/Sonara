"use client";

import { CompilationSettingsPage } from "@/components/compilations/compilation-settings";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="library.manage">
      <CompilationSettingsPage />
    </RequirePermission>
  );
}
