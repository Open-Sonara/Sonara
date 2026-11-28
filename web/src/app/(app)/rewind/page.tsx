"use client";

import { RewindHome } from "@/components/rewind/rewind-home";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="library.stream">
      <RewindHome />
    </RequirePermission>
  );
}
