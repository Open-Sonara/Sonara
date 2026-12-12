"use client";

import { useParams } from "next/navigation";
import { RecoveryPointPage } from "@/components/vault/point-detail";

/** Sonara Vault (Phase 40): one recovery point (vault.restore). */
export default function Page() {
  const params = useParams<{ id: string }>();
  return <RecoveryPointPage id={params?.id} />;
}
