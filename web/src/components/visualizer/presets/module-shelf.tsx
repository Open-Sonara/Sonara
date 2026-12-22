"use client";

/**
 * Sonara Visualizer (Phase 44), U1 in U2's gallery: "Module visualizers", the custom components of enabled modules that
 * draw to the music (`GET /visualizer/modules`), as far as this page may show them ("Custom components from modules" in
 * Settings → Appearance). "Start" shows one in the player's picture instead of a preset. No preview: a module's frame
 * only draws in the player, where it gets the page's analysis.
 */
import { useQuery } from "@tanstack/react-query";
import { Blocks, Play } from "lucide-react";
import { useMemo } from "react";
import { toast } from "sonner";
import { useComponents } from "@/components/modules/use-components";
import { ScrollRow } from "@/components/ui/scroll-row";
import { ToneBadge } from "@/components/ui/tone-badge";
import type { ModuleHealth } from "@/lib/api/types";
import { HEALTH_LABELS, healthTone } from "@/lib/modules/modules";
import { SHELF_SIZE } from "@/lib/viz-app/center/gallery";
import { useCanStartModules } from "@/lib/viz-app/center/hooks";
import { startModule } from "@/lib/viz-app/center/start";
import { vizModuleKeys, vizModulesApi, type VizModuleStage } from "@/lib/viz-app/modules";
import { hearsText } from "@/lib/viz-app/player";
import { PresetPicture } from "../preset-picture";

export interface ModuleVisualizer {
  stage: VizModuleStage;
  health: ModuleHealth;
}

/** The module visualizers this page can show: the server's list, only those of enabled modules custom components may come from. */
export function useModuleVisualizers(): ModuleVisualizer[] {
  const entries = useComponents("visualizer");
  // Asked only when this page has some to show (and custom components may come from modules).
  const list = useQuery({ queryKey: vizModuleKeys.all, queryFn: vizModulesApi.list, staleTime: 60_000, retry: false, enabled: entries.length > 0 });
  const stages = list.data?.visualizers;
  return useMemo(() => {
    const out: ModuleVisualizer[] = [];
    for (const stage of stages ?? []) {
      const entry = entries.find((e) => e.module.id === stage.module_id && e.component.id === stage.component_id);
      if (entry) out.push({ stage, health: entry.module.health });
    }
    return out;
  }, [stages, entries]);
}

function start(stage: VizModuleStage) {
  void startModule(stage)
    .then((started) => {
      if (!started) toast.error("The player isn’t there to show it in. Open the visualizer and try again.");
    })
    .catch(() => toast.error("The module visualizer couldn’t be started. The music isn’t affected."));
}

function ModuleCard({ item, canStart }: { item: ModuleVisualizer; canStart: boolean }) {
  const { stage, health } = item;
  const unwell = health === "unhealthy" || health === "degraded";
  return (
    <article className="group relative grid min-w-0 content-start gap-2" data-testid="viz-module-visualizer" data-ref={stage.ref}>
      <div className="relative overflow-hidden rounded-lg">
        <PresetPicture url={null} sizes="16rem" />
        <span className="absolute top-2 left-2 inline-flex items-center gap-1 rounded-full bg-background/85 px-2 py-0.5 text-xs font-medium shadow-sm">
          <Blocks aria-hidden className="size-3" />
          Module
        </span>
        {canStart && (
          <span aria-hidden className="pointer-events-none absolute right-2 bottom-2 grid size-10 place-items-center rounded-full bg-brand text-brand-foreground opacity-0 shadow-lg transition-opacity group-hover:opacity-100 group-focus-within:opacity-100 pointer-coarse:opacity-100">
            <Play className="size-4 translate-x-px" fill="currentColor" />
          </span>
        )}
      </div>
      <h4 className="min-w-0 text-sm font-medium">
        {canStart ? (
          <button
            type="button"
            onClick={() => start(stage)}
            className="block max-w-full truncate rounded-sm text-left outline-none after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring"
            title={stage.title}
            aria-label={`Start ${stage.title}`}
            data-testid="viz-module-start"
          >
            {stage.title}
          </button>
        ) : (
          <span className="block truncate" title={stage.title}>
            {stage.title}
          </span>
        )}
      </h4>
      <p className="truncate text-xs text-muted-foreground">By the module {stage.module_name}</p>
      <p className="text-xs text-muted-foreground">{hearsText(stage.hears)}</p>
      {stage.description && <p className="line-clamp-2 text-xs text-muted-foreground">{stage.description}</p>}
      {unwell && (
        <p className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground" data-testid="viz-module-health">
          <ToneBadge tone={healthTone(health)} className="px-1.5 font-normal">
            {HEALTH_LABELS[health] ?? health}
          </ToneBadge>
          {health === "unhealthy" ? "Its module didn’t answer the last check: the picture may not draw." : "Its module answers slowly: the picture may stutter."}
        </p>
      )}
    </article>
  );
}

/** The row in the gallery's first view; nothing while there are none this page can show. */
export function ModuleShelf() {
  const items = useModuleVisualizers();
  const canStart = useCanStartModules();
  if (!items.length) return null;
  return (
    <section aria-labelledby="viz-shelf-modules" className="grid min-w-0 gap-3" data-testid="viz-module-visualizers">
      <div className="grid min-w-0 gap-0.5">
        <h3 id="viz-shelf-modules" className="text-base font-semibold tracking-tight">
          Module visualizers
        </h3>
        <p className="text-sm text-muted-foreground">Drawn by your modules in their own frame, instead of a preset, so Sonara’s limits on flashing and motion don’t reach into them. Start one to see it in the player.</p>
      </div>
      <ScrollRow label="Module visualizers" buttonsAt="top-[calc((min(16rem,70vw)*9/16)/2)]">
        {items.slice(0, SHELF_SIZE).map((item) => (
          <li key={item.stage.ref} className="w-[min(16rem,70vw)] shrink-0 snap-start">
            <ModuleCard item={item} canStart={canStart} />
          </li>
        ))}
      </ScrollRow>
    </section>
  );
}
