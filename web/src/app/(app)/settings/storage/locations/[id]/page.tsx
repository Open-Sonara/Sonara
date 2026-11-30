"use client";

import { useParams } from "next/navigation";
import { LocationDetailPage } from "@/components/settings/storage/location-detail";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <LocationDetailPage key={id} id={decodeURIComponent(id)} />;
}
