"use client";

import { useParams } from "next/navigation";
import { RestoreDetail } from "@/components/vault/recovery/restore-detail";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <RestoreDetail key={id} id={id} />;
}
