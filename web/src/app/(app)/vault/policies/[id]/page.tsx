"use client";

import { useParams } from "next/navigation";
import { PolicyEditorPage } from "@/components/vault/policy-editor";

/** Sonara Vault (Phase 40): the policy editor (`new` for a new policy; vault.manage). */
export default function Page() {
  const params = useParams<{ id: string }>();
  return <PolicyEditorPage id={params?.id} />;
}
