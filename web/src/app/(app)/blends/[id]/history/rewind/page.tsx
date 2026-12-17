"use client";

import { useBlend } from "@/components/blend/blend-shell";
import { RewindList } from "@/components/blend/history/rewind";

/** Sonara Blend (Phase 42): every Blend Rewind of this Blend. */
export default function Page() {
  return <RewindList blend={useBlend()} />;
}
