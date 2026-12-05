"use client";

import { useParams } from "next/navigation";
import { ReleaseDetail } from "@/components/watch/center/release-detail";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <ReleaseDetail id={id} />;
}
