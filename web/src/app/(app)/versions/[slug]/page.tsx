"use client";

import { useParams } from "next/navigation";
import { VersionTypeTracks } from "@/components/versions/version-pages";

export default function Page() {
  const { slug } = useParams<{ slug: string }>();
  return <VersionTypeTracks key={slug} slug={slug} />;
}
