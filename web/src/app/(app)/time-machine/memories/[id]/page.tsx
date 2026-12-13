"use client";

import { use } from "react";
import { MemoryDetail } from "@/components/timemachine/memories/memory-detail";

/** Sonara Time Machine (Phase 41): one memory. */
export default function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <MemoryDetail key={id} id={id} />;
}
