import type { Metadata } from "next";
import type { ReactNode } from "react";
import { StorageShell } from "@/components/settings/storage/storage-shell";

export const metadata: Metadata = { title: "Storage" };

/** Phase 31: every page under /settings/storage shares the storage sub-navigation and the storage.manage check. */
export default function StorageLayout({ children }: { children: ReactNode }) {
  return <StorageShell>{children}</StorageShell>;
}
