"use client";

/**
 * Sonara Visualizer (Phase 44), U2: `/visualizer`, the presets. First rows to browse (what was used last, favorites, one's
 * own, what others share here, the community's), then all presets with their kinds to narrow them down; a search, filters
 * and an order turn it into one grid of what fits. Resting on a card plays a live preview; a click starts it in the player's view (`lib/viz-app/center/start.ts`),
 * or opens it up close while there is none. `?preset=<ref>` (search, pins, templates) shows that preset first;
 * `?view=community` lists the registry's.
 */
import { FileUp, Plus, SearchX, Waves, X } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { filtering, filterSearch, findPreset, type GalleryFilters, hiddenCategories, kinds, matches, readFilters, shelves, sorted } from "@/lib/viz-app/center/gallery";
import { useCanStart, useGallery } from "@/lib/viz-app/center/hooks";
import { newPresetHref } from "@/lib/viz-app/editor/links";
import { startPreset } from "@/lib/viz-app/center/start";
import type { GalleryPreset } from "@/lib/viz-app/center/types";
import { readPresetRef, VIZ_HOME, VIZ_SETTINGS, vizBuilt } from "@/lib/viz-app/nav";
import type { PresetRef } from "@/lib/viz-app/types";
import { usePreset, useVizCapabilities, useVizSettings } from "@/lib/viz-app/use-visualizer";
import { type CommunityEntry, CommunityDialog, CommunityShelf, CommunityView, useCommunity } from "./community";
import { type DialogPart, type Gallery, GalleryProvider, usePinnedPresets } from "./gallery-context";
import { activeFilters, GalleryToolbar } from "./gallery-toolbar";
import { AllPresets, CardsSkeleton, ResultsGrid, Shelves } from "./gallery-views";
import { ImportDialog } from "./import-dialog";
import { ModuleShelf } from "./module-shelf";
import { PresetCard } from "./preset-card";
import { PresetDialog } from "./preset-dialog";
import { useHoldPreviews } from "./use-preview";

function OpenedPreset({ preset: ref, listed, listing, onClose }: { preset: PresetRef; listed: GalleryPreset | null; listing: boolean; onClose: () => void }) {
  // Asked for on its own only when the list (once it's there) doesn't have it.
  const one = usePreset(listed || listing ? null : ref);
  const preset = listed ?? (one.data as GalleryPreset | undefined) ?? null;
  return (
    <section aria-labelledby="viz-opened-title" className="grid min-w-0 gap-3 rounded-xl border bg-card p-4" data-testid="viz-opened">
      <div className="flex items-center justify-between gap-2">
        <h3 id="viz-opened-title" className="text-base font-semibold tracking-tight">
          The preset you opened
        </h3>
        <Button variant="ghost" size="icon-sm" onClick={onClose} aria-label="Close: the preset you opened">
          <X aria-hidden />
        </Button>
      </div>
      {preset ? (
        <div className="grid gap-4 sm:grid-cols-[minmax(0,18rem)_1fr]">
          <PresetCard preset={preset} level={4} sizes="18rem" showCategory />
          {preset.description && <p className="text-sm text-pretty text-muted-foreground">{preset.description}</p>}
        </div>
      ) : listing || one.isPending ? (
        <LoadingRegion label="Loading the preset">
          <ListSkeleton rows={1} />
        </LoadingRegion>
      ) : isApiError(one.error) && one.error.status === 404 ? (
        <p className="text-sm text-muted-foreground">It isn’t there any more, or nobody shares it with you.</p>
      ) : (
        <ErrorState error={one.error} title="Couldn’t load the preset" onRetry={() => void one.refetch()} />
      )}
    </section>
  );
}

export function PresetsPage() {
  useHoldPreviews();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const filters = useMemo(() => readFilters(params), [params]);
  const opened = readPresetRef(params.get("preset"));
  const community = params.get("view") === "community";
  const settings = useVizSettings().data?.settings ?? null;
  const capabilities = useVizCapabilities().data ?? null;
  const categories = useMemo(() => capabilities?.categories ?? [], [capabilities]);
  const list = useGallery();
  const registry = useCommunity();
  const pinned = usePinnedPresets();
  const canStart = useCanStart();
  const [dialog, setDialog] = useState<{ ref: PresetRef; part: DialogPart; preset: GalleryPreset } | null>(null);
  const [entry, setEntry] = useState<CommunityEntry | null>(null);
  const [importing, setImporting] = useState(false);
  // After "Show all" or a kind, the keyboard goes on from what was found (the button that was pressed is gone).
  const toResults = useRef(false);
  const narrowTo = (changes: Partial<GalleryFilters>) => {
    toResults.current = true;
    setFilters(changes);
  };

  const go = useCallback(
    (search: string, how: "push" | "replace" = "push") => {
      const href = `${pathname}${search}`;
      if (how === "replace") router.replace(href, { scroll: false });
      else router.push(href, { scroll: false });
    },
    [pathname, router],
  );
  const setFilters = useCallback(
    (changes: Partial<GalleryFilters>, how: "push" | "replace" = "push") => {
      const search = filterSearch({ ...filters, ...changes }, params);
      if (!community) return go(search, how);
      const next = new URLSearchParams(search.slice(1));
      next.set("view", "community");
      go(`?${next.toString()}`, how);
    },
    [filters, params, community, go],
  );

  const categoryLabel = useCallback((id: string) => categories.find((c) => c.id === id)?.label ?? id, [categories]);
  const presets = useMemo(() => list.data?.items ?? [], [list.data]);
  const gallery: Gallery = useMemo(
    () => ({
      settings,
      capabilities,
      categoryLabel,
      pinned,
      canStart,
      open: (preset, part = "details") => setDialog({ ref: preset.ref, part, preset }),
      start: (preset) => {
        void startPreset(preset.ref).then((started) => {
          if (!started) setDialog({ ref: preset.ref, part: "details", preset });
        });
      },
    }),
    [settings, capabilities, categoryLabel, pinned, canStart, setDialog],
  );
  // The dialog follows the list (a favorite, a saved setting), and keeps what it had when the preset left it.
  const dialogPreset = dialog ? (findPreset(presets, dialog.ref) ?? dialog.preset) : null;

  const narrowing = filtering(filters);
  const found = useMemo(() => (narrowing || filters.sort !== "recommended" ? sorted(presets.filter((p) => matches(p, filters, categoryLabel)), filters.sort) : []), [presets, filters, narrowing, categoryLabel]);
  const rows = useMemo(() => shelves(presets), [presets]);
  useEffect(() => {
    if (!toResults.current || !(narrowing || filters.sort !== "recommended")) return;
    toResults.current = false;
    document.getElementById("viz-found")?.focus();
  }, [filters, narrowing]);
  const kindCounts = useMemo(() => kinds(presets, categories), [presets, categories]);
  const hidden = hiddenCategories(settings?.disabled_categories ?? [], categories);
  const chips = activeFilters(filters, categoryLabel);
  const canEdit = capabilities?.can_edit ?? false;
  const communityItems = registry.configured ? registry.items : [];

  let body: React.ReactNode;
  if (community) {
    body = <CommunityView q={filters.q} onOpen={setEntry} canManage={capabilities?.can_manage ?? false} />;
  } else if (list.isPending) {
    body = (
      <LoadingRegion label="Loading the presets">
        <CardsSkeleton />
      </LoadingRegion>
    );
  } else if (!list.data) {
    body = <ErrorState error={list.error} title="Couldn’t load the presets" onRetry={() => void list.refetch()} />;
  } else if (presets.length === 0) {
    body = <EmptyState icon={Waves} title="No presets to show" description="Every kind of preset is switched off in your settings." />;
  } else if (narrowing || filters.sort !== "recommended") {
    body = found.length ? (
      <ResultsGrid presets={found} label="Presets that fit" />
    ) : (
      <EmptyState
        icon={SearchX}
        title="Nothing fits"
        description={filters.q.trim() ? `No preset fits “${filters.q.trim()}” with these filters.` : "No preset fits these filters."}
        action={
          <Button variant="outline" onClick={() => go("")}>
            Show all presets
          </Button>
        }
      />
    );
  } else {
    body = (
      <>
        {rows.length > 0 && <Shelves rows={rows} onShowAll={narrowTo} />}
        {communityItems.length > 0 && <CommunityShelf items={communityItems} onOpen={setEntry} onShowAll={() => go("?view=community")} />}
        <ModuleShelf />
        <AllPresets presets={presets} kinds={kindCounts} onKind={(category) => narrowTo({ category })} />
      </>
    );
  }

  return (
    <GalleryProvider value={gallery}>
      <section aria-labelledby="viz-presets-title" className="grid min-w-0 gap-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="viz-presets-title" className="text-xl font-semibold tracking-tight">
            {community ? "From the community" : "Presets"}
          </h2>
          <div className="flex flex-wrap gap-2">
            {community && (
              <Button variant="ghost" asChild>
                <Link href={VIZ_HOME}>All presets</Link>
              </Button>
            )}
            {canEdit && vizBuilt("editor") && !community && (
              <Button variant="outline" asChild>
                <Link href={newPresetHref()} data-testid="viz-new-preset">
                  <Plus aria-hidden />
                  New preset
                </Link>
              </Button>
            )}
            {canEdit && (
              <Button variant="outline" onClick={() => setImporting(true)} data-testid="viz-import-open">
                <FileUp aria-hidden />
                Import
              </Button>
            )}
          </div>
        </div>
        {community ? null : <GalleryToolbar filters={filters} onChange={setFilters} categories={categories.filter((c) => !settings?.disabled_categories.includes(c.id))} />}
        {(narrowing || filters.sort !== "recommended") && !community && list.data && (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span id="viz-found" tabIndex={-1} aria-live="polite" className="text-muted-foreground outline-none" data-testid="viz-found">
              {found.length === 1 ? "1 preset" : `${found.length} presets`}
            </span>
            {chips.map((chip) => (
              <Button key={chip.key} variant="secondary" size="xs" onClick={() => setFilters(chip.without)} aria-label={`Remove the filter: ${chip.label}`}>
                {chip.label}
                <X aria-hidden />
              </Button>
            ))}
            {(chips.length > 0 || filters.q.trim()) && (
              <Button variant="ghost" size="xs" onClick={() => go("")}>
                Clear all
              </Button>
            )}
          </div>
        )}
        {community && registry.configured && <CommunitySearch q={filters.q} onChange={(q) => setFilters({ q }, "replace")} />}
        {opened && !community && <OpenedPreset key={opened} preset={opened} listed={findPreset(presets, opened)} listing={list.isPending} onClose={() => go(filterSearch(filters))} />}
        {body}
        {hidden.length > 0 && !community && (
          <p className="text-sm text-muted-foreground" data-testid="viz-hidden-categories">
            Not shown, switched off in your settings: {hidden.join(", ")}.{" "}
            {vizBuilt("settings") && (
              <Link href={VIZ_SETTINGS} className="font-medium text-foreground underline-offset-4 hover:underline">
                Change that
              </Link>
            )}
          </p>
        )}
      </section>
      <PresetDialog preset={dialogPreset} part={dialog?.part ?? "details"} onClose={() => setDialog(null)} />
      <CommunityDialog entry={entry ? (communityItems.find((e) => e.id === entry.id) ?? entry) : null} onClose={() => setEntry(null)} />
      <ImportDialog open={importing} onOpenChange={setImporting} />
    </GalleryProvider>
  );
}

function CommunitySearch({ q, onChange }: { q: string; onChange: (q: string) => void }) {
  return (
    <div className="max-w-md">
      <Input type="search" aria-label="Search the community’s presets" placeholder="Search the community’s presets" defaultValue={q} onChange={(e) => onChange(e.target.value.slice(0, 100))} autoComplete="off" />
    </div>
  );
}
