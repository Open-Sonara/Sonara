"use client";

import { useParams } from "next/navigation";
import { TrackPage } from "@/components/versions/version-pages";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <TrackPage key={id} trackId={id} />;
}
