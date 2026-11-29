"use client";

import { useQueries, useQuery } from "@tanstack/react-query";
import { Puzzle } from "lucide-react";
import { useMemo } from "react";
import { Skeleton } from "@/components/ui/skeleton";
import { modulesApi } from "@/lib/api/endpoints";
import type { MarkerSet, ModuleContentItem, ModuleExtensions, ModuleSlot as ModuleSlotItem, ModuleSlotContext, ModuleSlotName } from "@/lib/api/types";
import { mergeMarkerSets } from "@/lib/player/markers";
import { PLAYER_EXTRA_BLOCKS, slotContextParams, slotRefreshMs } from "@/lib/modules/slots";
import { cn } from "@/lib/utils";
import { ModuleBlocks, moduleProblem, ModuleSource } from "./blocks";
import { ComponentFrame } from "./component-frame";
import { useEmbedComponent } from "./use-components";
import { useModuleItems } from "./use-extensions";

type ModuleRef = ModuleExtensions["module"];

/**
 * A page, card, panel or section's content: declarative blocks from `source`, or the module's `embed` component.
 * A component that isn't available (custom components switched off, files not here) shows nothing.
 */
export function ModuleItemContent({
  module,
  item,
  refreshS,
  headingLevel = 3,
  context,
}: {
  module: ModuleRef;
  item: ModuleContentItem;
  refreshS?: number | null;
  headingLevel?: 2 | 3;
  context?: Record<string, string>;
}) {
  const embed = useEmbedComponent(module.id, item.component);
  if (item.component) return embed ? <ComponentFrame entry={embed} context={context} title={item.title} /> : null;
  if (!item.source) return null;
  return <ModuleSource moduleId={module.id} moduleName={module.name} source={item.source} refreshS={refreshS} headingLevel={headingLevel} />;
}

/** One slot item's content for its context, refreshed every `refresh_s`; a failure is a small inline note. */
function SlotSource({ module, item, params, compact }: { module: ModuleRef; item: ModuleSlotItem; params: Partial<Record<ModuleSlotContext, string>>; compact: boolean }) {
  const page = useQuery({
    queryKey: ["modules", "slot", module.id, item.id, params],
    queryFn: ({ signal }) => modulesApi.slot(module.id, item.id, params, signal),
    retry: false,
    staleTime: 30_000,
    refetchInterval: (q) => slotRefreshMs(q.state.data?.refresh_s, item.refresh_s),
  });
  if (page.isPending) return compact ? null : <Skeleton className="h-10" />;
  if (page.isError)
    return (
      <p role="status" className="text-xs text-muted-foreground" data-testid="slot-unavailable">
        {moduleProblem(page.error, module.name)}
      </p>
    );
  return <ModuleBlocks moduleId={module.id} moduleName={module.name} blocks={page.data.blocks} headingLevel={3} only={compact ? PLAYER_EXTRA_BLOCKS : undefined} />;
}

function SlotItem({ module, item, params, compact }: { module: ModuleRef; item: ModuleSlotItem; params: Partial<Record<ModuleSlotContext, string>>; compact: boolean }) {
  const embed = useEmbedComponent(module.id, item.component);
  const context = params as Record<string, string>;
  if (item.component && !embed) return null;
  const body = item.component && embed ? <ComponentFrame entry={embed} context={context} title={item.title} /> : <SlotSource module={module} item={item} params={params} compact={compact} />;
  if (compact)
    return (
      <div className="flex min-w-0 items-center [&_[data-testid=module-blocks]]:flex [&_[data-testid=module-blocks]]:flex-wrap [&_[data-testid=module-blocks]]:items-center [&_[data-testid=module-blocks]]:gap-1" aria-label={`${item.title} from ${module.name}`} role="group" data-testid="module-slot-item">
        {body}
      </div>
    );
  return (
    <section aria-label={item.title} className="grid min-w-0 gap-2" data-testid="module-slot-item">
      <p className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
        <Puzzle className="size-3.5 shrink-0" aria-hidden />
        <span className="truncate">
          <span className="font-medium text-foreground">{item.title}</span> · {module.name}
        </span>
      </p>
      {body}
    </section>
  );
}

/**
 * Content modules put in one of the web app's places (`frontend.slots`), for that place's context: the album's,
 * artist's, playlist's or track's id, or what is playing. Renders nothing when no module uses the place.
 */
export function ModuleSlot({
  slot,
  context = {},
  className,
}: {
  slot: ModuleSlotName;
  context?: Partial<Record<ModuleSlotContext, string | null | undefined>>;
  className?: string;
}) {
  const items = useModuleItems("slots").filter(({ item }) => item.slot === slot);
  const compact = slot === "player.extra";
  const shown = items.flatMap(({ module, item }) => {
    const params = slotContextParams(item, context);
    return params ? [{ module, item, params }] : [];
  });
  if (shown.length === 0) return null;
  return (
    <div className={cn(compact ? "flex min-w-0 items-center gap-1" : "grid min-w-0 gap-4", className)} data-testid="module-slot" data-slot-name={slot}>
      {shown.map(({ module, item, params }) => (
        <SlotItem key={`${module.id}:${item.id}:${JSON.stringify(params)}`} module={module} item={item} params={params} compact={compact} />
      ))}
    </div>
  );
}

/** Marks and ranges from every module with `seek_bar_markers`, for the playing track (failures are left out). */
export function useSeekMarkers(trackId: string | null): MarkerSet | null {
  const items = useModuleItems("seek_bar_markers");
  const results = useQueries({
    queries: items.map(({ module, item }) => ({
      queryKey: ["modules", "markers", module.id, item.id, trackId],
      queryFn: ({ signal }: { signal: AbortSignal }) => modulesApi.markers(module.id, item.id, trackId!, signal),
      enabled: Boolean(trackId),
      retry: false,
      staleTime: 5 * 60_000,
    })),
  });
  const sets = results.map((r) => r.data);
  const key = JSON.stringify(sets);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- the sets' content, not the array identity
  return useMemo(() => (trackId && sets.some(Boolean) ? mergeMarkerSets(sets) : null), [trackId, key]);
}
