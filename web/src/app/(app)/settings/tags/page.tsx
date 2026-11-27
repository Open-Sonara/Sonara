"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { TagsManager } from "@/components/settings/tags-manager";

export default function Page() {
  return (
    <RequirePermission permission="metadata.edit">
      <TagsManager />
    </RequirePermission>
  );
}
