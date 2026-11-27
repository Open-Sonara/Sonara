"use client";

import { LibraryRootsManager } from "@/components/settings/library-roots-manager";
import { LibraryScans } from "@/components/settings/library-scans";
import { PageIntro } from "@/components/settings/settings-section";
import { RequirePermission } from "@/components/settings/settings-nav";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";

export default function LibrarySettingsPage() {
  const user = useCurrentUser();
  return (
    <RequirePermission permission="library.manage">
      <div className="grid min-w-0 gap-6">
        <div className="grid min-w-0 gap-5">
          <PageIntro
            title="Library folders"
            description="Folders Sonara reads music from. Removing a folder only makes Sonara forget it; files are never deleted."
          />
          <LibraryRootsManager />
        </div>
        {hasPermission(user, "library.scan") && <LibraryScans />}
      </div>
    </RequirePermission>
  );
}
