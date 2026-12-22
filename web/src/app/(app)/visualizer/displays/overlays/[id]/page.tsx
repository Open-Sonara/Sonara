"use client";

import { useParams } from "next/navigation";
import { OverlayBuilderPage } from "@/components/visualizer/displays/overlay-builder";

/** Sonara Visualizer (Phase 44): one overlay for streaming software, its parts and its address. */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <OverlayBuilderPage id={id} />;
}
