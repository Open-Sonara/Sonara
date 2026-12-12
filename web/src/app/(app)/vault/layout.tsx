"use client";

import type { ReactNode } from "react";
import { VaultShell } from "@/components/vault/vault-shell";

/** Sonara Vault (Phase 40): the Vault center's frame and section links around every page under it. */
export default function VaultLayout({ children }: { children: ReactNode }) {
  return <VaultShell>{children}</VaultShell>;
}
