"use client";

import { useParams } from "next/navigation";
import { MixPage } from "@/components/discovery/mix-page";

export default function MixRoute() {
  const { id } = useParams<{ id: string }>();
  return <MixPage key={id} id={decodeURIComponent(id)} />;
}
