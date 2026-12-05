"use client";

import { Suspense } from "react";
import { DiscoveryInboxPage } from "@/components/watch/discovery/inbox-page";

/** Sonara Watch (Phase 37), WD: the Discovery Inbox (`?artist_id=` shows one artist's items). */
export default function Page() {
  return (
    <Suspense fallback={null}>
      <DiscoveryInboxPage />
    </Suspense>
  );
}
