"use client";

import { useParams } from "next/navigation";
import { PlanDetail } from "@/components/migration/plans";

/** Sonara Migration (Phase 38): one saved configuration. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <PlanDetail key={id} id={id} />;
}
