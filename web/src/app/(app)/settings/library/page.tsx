"use client";

import { LibraryRootsManager } from "@/components/settings/library-roots-manager";
import { PageIntro } from "@/components/settings/settings-section";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function LibrarySettingsPage() {
  return (
    <RequirePermission permission="library.manage">
      <div className="grid gap-5">
        <PageIntro
          title="Library folders"
          description="Folders Sonara reads music from. Removing a folder only makes Sonara forget it; files are never deleted. Scanning arrives in Phase 2."
        />
        <LibraryRootsManager />
      </div>
    </RequirePermission>
  );
}
