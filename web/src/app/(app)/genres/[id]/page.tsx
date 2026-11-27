"use client";

import { useParams } from "next/navigation";
import { GenreDetail } from "@/components/genres/genre-detail";

export default function GenrePage() {
  const { id } = useParams<{ id: string }>();
  return <GenreDetail key={id} id={id} />;
}
