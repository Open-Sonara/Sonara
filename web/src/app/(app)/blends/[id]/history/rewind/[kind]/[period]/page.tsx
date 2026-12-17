"use client";

import { useParams } from "next/navigation";
import { useBlend } from "@/components/blend/blend-shell";
import { RecapView } from "@/components/blend/history/rewind";

/** Sonara Blend (Phase 42): one Blend Rewind (a month, a year or all time). */
export default function Page() {
  const { kind, period } = useParams<{ kind: string; period: string }>();
  return <RecapView blend={useBlend()} kind={kind} period={decodeURIComponent(period)} />;
}
