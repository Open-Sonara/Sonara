"use client";

import { use } from "react";
import { EditorPage } from "@/components/visualizer/editor/editor-page";

/** Sonara Visualizer (Phase 44): the preset editor (`new` for a new preset, `?from=<ref>` to start from another one). */
export default function VisualizerEditPage({ params }: { params: Promise<{ ref: string }> }) {
  const { ref } = use(params);
  const decoded = decodeURIComponent(ref);
  return <EditorPage key={decoded} refParam={decoded} />;
}
