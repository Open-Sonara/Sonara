"use client";

import { Suspense } from "react";
import { ParticipantsPage } from "@/components/blend/people/participants-page";

/** Sonara Blend (Phase 42): who is in a Blend, invitations, roles, handing over and leaving. */
export default function Page() {
  return (
    <Suspense>
      <ParticipantsPage />
    </Suspense>
  );
}
