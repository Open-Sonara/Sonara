"use client";

/**
 * Sonara Visualizer (Phase 44): `/visualizer`, all presets you can use: those that come with Sonara, yours, and what others
 * here share. The foundation's plain version; U2's gallery (search, filters, previews, starting one) takes its place.
 * `?preset=<ref>` (search, pins, applied templates) shows that preset first.
 */
import { Waves } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { readPresetRef, VIZ_HOME } from "@/lib/viz-app/nav";
import type { PresetRef } from "@/lib/viz-app/types";
import { usePreset, usePresets, useVizCapabilities } from "@/lib/viz-app/use-visualizer";
import { PresetCard } from "./preset-card";

const GRID = "grid grid-cols-1 gap-x-4 gap-y-6 min-[420px]:grid-cols-2 sm:grid-cols-3 xl:grid-cols-4";

/** The names of the kinds of presets; the id while they load, or for one this server doesn't know. */
function useCategoryName() {
  const categories = useVizCapabilities().data?.categories;
  return (id: string) => categories?.find((c) => c.id === id)?.label ?? id;
}

function OpenedPreset({ preset: ref }: { preset: PresetRef }) {
  const name = useCategoryName();
  const preset = usePreset(ref);
  return (
    <section aria-labelledby="viz-opened-title" className="grid min-w-0 gap-3" data-testid="viz-opened">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="viz-opened-title" className="text-base font-semibold tracking-tight">
          The preset you opened
        </h2>
        <Button asChild variant="ghost" size="sm">
          <Link href={VIZ_HOME}>Show all presets</Link>
        </Button>
      </div>
      {preset.isPending ? (
        <LoadingRegion label="Loading the preset">
          <ListSkeleton rows={1} />
        </LoadingRegion>
      ) : preset.data ? (
        <div className={GRID}>
          <PresetCard preset={preset.data} category={name(preset.data.category)} />
        </div>
      ) : isApiError(preset.error) && preset.error.status === 404 ? (
        <p className="text-sm text-muted-foreground">It isn’t there any more, or nobody shares it with you.</p>
      ) : (
        <ErrorState error={preset.error} title="Couldn’t load the preset" onRetry={() => void preset.refetch()} />
      )}
    </section>
  );
}

export function PresetsPage() {
  const opened = readPresetRef(useSearchParams().get("preset"));
  const name = useCategoryName();
  const list = usePresets();
  const presets = list.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <>
      {opened && <OpenedPreset key={opened} preset={opened} />}
      <section aria-labelledby="viz-presets-title" className="grid min-w-0 gap-4">
        <h2 id="viz-presets-title" className="text-base font-semibold tracking-tight">
          Presets
        </h2>
        {list.isPending ? (
          <LoadingRegion label="Loading the presets">
            <ListSkeleton rows={3} />
          </LoadingRegion>
        ) : !list.data ? (
          <ErrorState error={list.error} title="Couldn’t load the presets" onRetry={() => void list.refetch()} />
        ) : presets.length === 0 ? (
          <EmptyState icon={Waves} title="No presets to show" description="Every kind of preset is switched off in your settings." />
        ) : (
          <>
            <ul className={GRID} data-testid="viz-presets">
              {presets.map((p) => (
                <li key={p.ref} className="min-w-0">
                  <PresetCard preset={p} category={name(p.category)} />
                </li>
              ))}
            </ul>
            {list.hasNextPage && (
              <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
                {list.isFetchingNextPage ? "Loading…" : "Show more"}
              </Button>
            )}
          </>
        )}
      </section>
    </>
  );
}
