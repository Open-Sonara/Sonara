"use client";

import { useParams } from "next/navigation";
import { ProviderDetailPage } from "@/components/settings/storage/providers-page";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <ProviderDetailPage key={id} id={decodeURIComponent(id)} />;
}
