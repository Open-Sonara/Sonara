"use client";

import { useParams } from "next/navigation";
import { ModulePage } from "@/components/modules/module-page";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return (
    <RequirePermission permission="system.manage">
      <ModulePage key={id} id={decodeURIComponent(id)} />
    </RequirePermission>
  );
}
