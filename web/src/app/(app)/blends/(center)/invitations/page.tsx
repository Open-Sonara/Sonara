"use client";

import { Suspense } from "react";
import { InvitationsPage } from "@/components/blend/people/invitations-page";
import { ListSkeleton } from "@/components/ui/states";

/** Sonara Blend (Phase 42): invitations addressed to you (`?blend=<id>` opens one). */
export default function Page() {
  return (
    <Suspense fallback={<ListSkeleton rows={3} />}>
      <InvitationsPage />
    </Suspense>
  );
}
