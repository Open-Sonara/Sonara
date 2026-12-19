"use client";

import { useParams } from "next/navigation";
import { AlbumPage } from "@/components/insights/one/album-page";

/** Sonara Insights (Phase 43): you and one album. */
export default function Page() {
  const params = useParams<{ id: string }>();
  return <AlbumPage key={params.id} id={params.id} />;
}
