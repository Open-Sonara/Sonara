"use client";

import { useParams } from "next/navigation";
import { ModuleDestinationPage } from "@/components/modules/extension-surfaces";

export default function Page() {
  const { id, item } = useParams<{ id: string; item: string }>();
  return <ModuleDestinationPage key={`${id}/${item}`} moduleId={decodeURIComponent(id)} itemId={decodeURIComponent(item)} />;
}
