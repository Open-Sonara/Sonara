"use client";

import { useParams } from "next/navigation";
import { CompilationEditor } from "@/components/compilations/editor";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return (
    <RequirePermission permission="imports.create">
      <CompilationEditor key={id} id={id} />
    </RequirePermission>
  );
}
