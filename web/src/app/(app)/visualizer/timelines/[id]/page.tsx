import { TimelineEditorPage } from "@/components/visualizer/timelines/editor-page";

/** Sonara Visualizer (Phase 44): one timeline in the editor. */
export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <TimelineEditorPage id={id} />;
}
