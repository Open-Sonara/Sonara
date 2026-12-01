"use client";

import { MissingOriginals } from "@/components/discovery/missing-originals";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="library.view">
      <MissingOriginals />
    </RequirePermission>
  );
}
