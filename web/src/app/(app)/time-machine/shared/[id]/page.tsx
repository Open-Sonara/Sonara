"use client";

import { use } from "react";
import { SharedWithMeView } from "@/components/timemachine/sharing/shared-with-me";

/** Sonara Time Machine (Phase 41): one share made with you, read-only. */
export default function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <SharedWithMeView key={id} id={id} />;
}
