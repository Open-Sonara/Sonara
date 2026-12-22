"use client";

import { useParams } from "next/navigation";
import { LightDevicePage } from "@/components/visualizer/lights/device-editor";

/** Sonara Visualizer (Phase 44): one light of this server (administrators). */
export default function Page() {
  const { id } = useParams<{ id: string }>();
  return <LightDevicePage id={id} />;
}
