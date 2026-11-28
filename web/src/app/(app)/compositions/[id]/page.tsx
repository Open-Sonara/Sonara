"use client";

import { useParams } from "next/navigation";
import { CompositionPage } from "@/components/versions/version-pages";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <CompositionPage key={id} id={id} />;
}
