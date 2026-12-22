"use client";

/**
 * Sonara Visualizer (Phase 44): `/visualizer/timelines/[id]`. Loads the timeline and, with `import()`, the parts of the
 * engine the editor needs for its lists; then the editor.
 */
import { ListMusic } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { loadTimelineEngine, type TimelineEngine } from "@/lib/viz-app/timelines/engine";
import { TIMELINES_HREF } from "@/lib/viz-app/timelines/links";
import { useTimeline } from "@/lib/viz-app/timelines/use-timelines";
import { useVizCapabilities } from "@/lib/viz-app/use-visualizer";
import { TimelineEditor } from "./editor";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function useTimelineEngine() {
  const [engine, setEngine] = useState<TimelineEngine | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let gone = false;
    loadTimelineEngine().then(
      (e) => !gone && setEngine(e),
      (e: unknown) => !gone && setError(e),
    );
    return () => {
      gone = true;
    };
  }, [attempt]);
  return {
    engine,
    error,
    retry: () => {
      setError(null);
      setAttempt((n) => n + 1);
    },
  };
}

export function TimelineEditorPage({ id }: { id: string }) {
  const valid = UUID.test(id);
  const timeline = useTimeline(valid ? id : null);
  const capabilities = useVizCapabilities();
  const engine = useTimelineEngine();
  if (!valid || (timeline.error && isApiError(timeline.error) && timeline.error.status === 404)) {
    return (
      <EmptyState
        icon={ListMusic}
        title="This timeline isn’t there"
        description="It was deleted, or it isn’t shared with you."
        action={
          <Button asChild variant="outline">
            <Link href={TIMELINES_HREF}>All timelines</Link>
          </Button>
        }
      />
    );
  }
  if (timeline.error && !timeline.data) return <ErrorState error={timeline.error} title="Couldn’t load the timeline" onRetry={() => void timeline.refetch()} />;
  if (engine.error) return <ErrorState error={engine.error} title="Couldn’t load the editor" onRetry={engine.retry} />;
  if (!timeline.data || !engine.engine || capabilities.isPending) {
    return (
      <LoadingRegion label="Loading the timeline">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  }
  // A new editor for another timeline (a copy was opened): nothing of the last one stays.
  return <TimelineEditor key={timeline.data.id} timeline={timeline.data} engine={engine.engine} canEdit={capabilities.data?.can_edit ?? false} />;
}
