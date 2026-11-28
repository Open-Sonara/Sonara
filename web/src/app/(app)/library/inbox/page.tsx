"use client";

import { Suspense } from "react";
import { InboxPage } from "@/components/inbox/inbox-page";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="library.manage">
      <Suspense fallback={null}>
        <InboxPage />
      </Suspense>
    </RequirePermission>
  );
}
