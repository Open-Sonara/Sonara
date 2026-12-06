"use client";

import { useParams } from "next/navigation";
import { SourceDetail } from "@/components/migration/sources";

/** Sonara Migration (Phase 38): one connected source. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <SourceDetail key={id} id={id} />;
}
