"use client";

/**
 * Sonara Visualizer (Phase 44), U2: presets and collections from the community, through the Sonara registry (a directory
 * of signed templates). Facts first: what the directory says, then what Sonara works out from the file itself (how it
 * flashes and moves, what it needs, shader code) before anything is installed. Versions, updates and uninstalling here;
 * nothing at all while this server has no directory. No account anywhere is needed.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Download, Library, Pause, Play, RefreshCw, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { ScrollRow } from "@/components/ui/scroll-row";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { registryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { RegistryCatalog, TemplateApplyResult, TemplateDetail } from "@/lib/api/types";
import { formatDate } from "@/lib/utils/format";
import { centerApi } from "@/lib/viz-app/center/api";
import { FLASHING_WORDS, type Mark, MOTION_WORDS, needsWebgl, presetMarks, SHELF_SIZE, WEIGHT_SENTENCES, weightOf } from "@/lib/viz-app/center/gallery";
import type { TemplateVizFacts, VizRegistryTemplate } from "@/lib/viz-app/center/types";
import { vizKeys } from "@/lib/viz-app/keys";
import { presetHref } from "@/lib/viz-app/nav";
import { PresetPicture } from "../preset-picture";
import { useGalleryContext } from "./gallery-context";
import { previewLabel, usePreview } from "./use-preview";

const VIZ_KINDS = ["visualizer_preset", "visualizer_collection"];
/** The same list the Templates page and the themes read. */
const CATALOG_KEY = ["registry", "catalog"] as const;

export type CommunityEntry = VizRegistryTemplate;
type Detail = TemplateDetail & { visualizer?: Partial<TemplateVizFacts> | null };
/** What S1 answers for a collection besides the foundation's fields. */
type Applied = TemplateApplyResult & { collection_id?: string | null };

/** The Visualizer's templates of the directory; `configured: false` when this server has none. */
export function useCommunity(enabled = true) {
  const catalog = useQuery({ queryKey: CATALOG_KEY, queryFn: registryApi.catalog, staleTime: 5 * 60_000, retry: false, enabled });
  const data = catalog.data as (Omit<RegistryCatalog, "templates"> & { templates: CommunityEntry[] }) | undefined;
  const items = (data?.templates ?? []).filter((t) => VIZ_KINDS.includes(t.kind));
  return { query: catalog, configured: data?.configured ?? false, items };
}

/** The marks of what the directory says, the same as a preset's. */
function entryMarks(entry: CommunityEntry): Mark[] {
  const facts = entry.visualizer;
  const marks: Mark[] = [];
  if (facts?.motion) marks.push({ key: "motion", label: MOTION_WORDS[facts.motion], tone: "neutral" });
  if (facts?.flashing && facts.flashing !== "none") marks.push({ key: "flashing", label: FLASHING_WORDS[facts.flashing], tone: facts.flashing === "strong" ? "bad" : "warning" });
  return marks;
}

function kindWords(entry: Pick<CommunityEntry, "kind" | "visualizer">): string {
  if (entry.kind !== "visualizer_collection") return "Preset";
  const presets = entry.visualizer?.presets;
  const count = Array.isArray(presets) ? presets.length : typeof presets === "number" ? presets : null;
  return count ? `Collection of ${count}` : "Collection";
}

function CommunityCard({ entry, onOpen, level = 4 }: { entry: CommunityEntry; onOpen: (entry: CommunityEntry) => void; level?: 3 | 4 }) {
  const gallery = useGalleryContext();
  const Heading = level === 4 ? "h4" : "h3";
  const category = entry.visualizer?.category ? gallery.categoryLabel(entry.visualizer.category) : null;
  return (
    <article className="group relative grid min-w-0 content-start gap-2" data-testid="viz-community-entry" data-id={entry.id}>
      <div className="relative overflow-hidden rounded-lg">
        <PresetPicture url={null} sizes="16rem" />
        {entry.kind === "visualizer_collection" && (
          <span className="absolute top-2 left-2 inline-flex items-center gap-1 rounded-full bg-background/85 px-2 py-0.5 text-xs font-medium shadow-sm">
            <Library aria-hidden className="size-3" />
            Collection
          </span>
        )}
      </div>
      <Heading className="min-w-0 text-sm font-medium">
        <button type="button" onClick={() => onOpen(entry)} className="block max-w-full truncate rounded-sm text-left outline-none after:absolute after:inset-0 hover:underline focus-visible:ring-2 focus-visible:ring-ring" title={entry.name}>
          {entry.name}
        </button>
      </Heading>
      <p className="truncate text-xs text-muted-foreground">{[`By ${entry.author || "someone"}`, category ?? kindWords(entry)].join(" · ")}</p>
      <ul className="flex flex-wrap gap-1" aria-label="About it">
        {entry.official && (
          <li>
            <ToneBadge tone="good" className="px-1.5 font-normal">
              Official
            </ToneBadge>
          </li>
        )}
        {entry.update_available ? (
          <li>
            <ToneBadge tone="warning" className="px-1.5 font-normal">
              Update: {entry.update_available}
            </ToneBadge>
          </li>
        ) : entry.installed_version ? (
          <li>
            <ToneBadge tone="neutral" className="px-1.5 font-normal">
              Installed
            </ToneBadge>
          </li>
        ) : null}
        {entryMarks(entry).map((m) => (
          <li key={m.key}>
            <ToneBadge tone={m.tone} className="px-1.5 font-normal">
              {m.label}
            </ToneBadge>
          </li>
        ))}
      </ul>
    </article>
  );
}

/** The row in the gallery's first view. */
export function CommunityShelf({ items, onOpen, onShowAll }: { items: CommunityEntry[]; onOpen: (entry: CommunityEntry) => void; onShowAll: () => void }) {
  return (
    <section aria-labelledby="viz-shelf-community" className="grid min-w-0 gap-3" data-testid="viz-community">
      <div className="flex items-end justify-between gap-3">
        <div className="grid min-w-0 gap-0.5">
          <h3 id="viz-shelf-community" className="text-base font-semibold tracking-tight">
            From the community
          </h3>
          <p className="truncate text-sm text-muted-foreground">Signed presets and collections from the Sonara registry.</p>
        </div>
        <Button variant="ghost" size="sm" className="shrink-0" onClick={onShowAll} aria-label={`Show all ${items.length}: From the community`}>
          Show all
        </Button>
      </div>
      <ScrollRow label="From the community" buttonsAt="top-[calc((min(16rem,70vw)*9/16)/2)]">
        {items.slice(0, SHELF_SIZE).map((entry) => (
          <li key={entry.id} className="w-[min(16rem,70vw)] shrink-0 snap-start">
            <CommunityCard entry={entry} onOpen={onOpen} />
          </li>
        ))}
      </ScrollRow>
    </section>
  );
}

/** `?view=community`: everything of the directory, with a search. */
export function CommunityView({ q, onOpen, canManage }: { q: string; onOpen: (entry: CommunityEntry) => void; canManage: boolean }) {
  const { query, configured, items } = useCommunity();
  if (query.isPending)
    return (
      <LoadingRegion label="Loading the community’s presets">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t reach the registry" onRetry={() => void query.refetch()} />;
  if (!configured)
    return (
      <EmptyState
        icon={Library}
        title="No community directory here"
        description={canManage ? "This server has no registry. You can add its address in Settings → Modules → Directory. Files from the community can still be imported." : "This server has no registry. Files from the community can still be imported."}
        action={
          canManage ? (
            <Button variant="outline" asChild>
              <Link href="/settings/modules">Open the module settings</Link>
            </Button>
          ) : undefined
        }
      />
    );
  const words = q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const found = items.filter((e) => words.every((w) => [e.name, e.description, e.author, ...(e.tags ?? [])].join(" ").toLowerCase().includes(w)));
  if (!items.length) return <EmptyState icon={Library} title="Nothing for the Visualizer yet" description="The registry has no presets or collections for it so far." />;
  if (!found.length) return <EmptyState icon={Library} title="Nothing fits" description="Try other words." />;
  return (
    <ul className="grid grid-cols-1 gap-x-4 gap-y-6 min-[420px]:grid-cols-2 sm:grid-cols-3 xl:grid-cols-4" aria-label="From the community" data-testid="viz-community-all">
      {found.map((entry) => (
        <li key={entry.id} className="min-w-0">
          <CommunityCard entry={entry} onOpen={onOpen} level={3} />
        </li>
      ))}
    </ul>
  );
}

// --- one entry ----------------------------------------------------------------------------------------------------------------

export function CommunityDialog({ entry, onClose }: { entry: CommunityEntry | null; onClose: () => void }) {
  return (
    <Dialog open={entry !== null} onOpenChange={(open) => !open && onClose()}>
      {entry && (
        <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-xl" data-testid="viz-community-dialog">
          <EntryBody key={entry.id} entry={entry} onClose={onClose} />
        </DialogContent>
      )}
    </Dialog>
  );
}

function EntryBody({ entry, onClose }: { entry: CommunityEntry; onClose: () => void }) {
  const gallery = useGalleryContext();
  const queryClient = useQueryClient();
  const compatible = entry.releases.filter((r) => !r.problems?.length);
  const [version, setVersion] = useState<string>(entry.latest_compatible ?? entry.latest ?? compatible[0]?.version ?? "");
  const [confirm, setConfirm] = useState(false);
  const [installed, setInstalled] = useState<Applied | null>(null);
  const detail = useQuery({ queryKey: ["registry", "template", entry.id, version], queryFn: () => registryApi.template(entry.id, version || undefined) as Promise<Detail>, retry: false, staleTime: 10 * 60_000 });
  const facts = detail.data?.visualizer ?? null;
  const preset = entry.kind === "visualizer_preset";
  const { container, state, active, start, stop } = usePreview({ ref: null, document: detail.data?.content }, gallery.settings?.safety);
  const refresh = () => Promise.all([queryClient.invalidateQueries({ queryKey: CATALOG_KEY }), queryClient.invalidateQueries({ queryKey: vizKeys.all })]);
  const install = useMutation({
    mutationFn: (): Promise<Applied> => registryApi.applyTemplate(entry.id, version ? { version } : {}),
    onSuccess: async (answer) => {
      setInstalled(answer);
      await refresh();
      const lost = answer.lost?.length ? ` ${answer.lost.length === 1 ? "One change of yours" : `${answer.lost.length} changes of yours`} no longer fit and went.` : "";
      toast.success(`“${answer.name ?? entry.name}” is installed.${lost}`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t install it.")),
  });
  const uninstall = useMutation({
    mutationFn: () => centerApi.uninstallPackage(entry.id),
    onSuccess: async () => {
      await refresh();
      toast.success(`Uninstalled “${entry.name}”. It’s in the recycle bin for a while.`);
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t uninstall it.")),
  });
  const canEdit = gallery.capabilities?.can_edit ?? false;
  const has = entry.installed_version;
  const action = !has ? "Install" : version !== has ? `Install version ${version}` : null;
  const marks = facts?.flashing && facts.motion ? presetMarks({ flashing: facts.flashing, motion: facts.motion, requirements: facts.requirements ?? {} }) : entryMarks(entry);
  const weight = facts?.requirements ? weightOf({ requirements: facts.requirements }) : null;
  const release = entry.releases.find((r) => r.version === version);
  const openHref = installed?.preset_ref ? presetHref(installed.preset_ref) : installed?.collection_id ? `/visualizer/collections/${installed.collection_id}` : null;
  const code = Boolean(facts?.requirements?.code);
  return (
    <>
      <DialogHeader className="pr-8">
        <DialogTitle className="text-lg">{entry.name}</DialogTitle>
        <DialogDescription>
          {kindWords(entry)} by {entry.author || "someone"}
          {entry.official ? " · official" : " · from the community"}
        </DialogDescription>
      </DialogHeader>
      {preset && (
        <div className="grid gap-2">
          <div className="relative overflow-hidden rounded-lg">
            <PresetPicture url={null} sizes="36rem" className={state?.phase === "running" ? "opacity-0" : undefined} />
            <div ref={container} className="absolute inset-0" aria-hidden />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs text-muted-foreground" role="status">
              {previewLabel(state) ?? (code ? "It brings shader code: it runs only when you ask for the preview." : "Nothing of it runs until you ask for the preview.")}
            </p>
            <Button variant="outline" size="sm" onClick={() => (active ? stop() : start(true))} disabled={!detail.data}>
              {active ? <Pause aria-hidden /> : <Play aria-hidden />}
              {active ? "Stop the preview" : "Preview"}
            </Button>
          </div>
        </div>
      )}
      {entry.description && <p className="text-sm text-pretty">{entry.description}</p>}
      {marks.length > 0 && (
        <ul className="flex flex-wrap gap-1" aria-label="About it">
          {marks.map((m) => (
            <li key={m.key}>
              <ToneBadge tone={m.tone} className="font-normal">
                {m.label}
              </ToneBadge>
            </li>
          ))}
        </ul>
      )}
      {detail.isPending ? (
        <LoadingRegion label="Reading the file">
          <ListSkeleton rows={2} />
        </LoadingRegion>
      ) : detail.isError ? (
        <ErrorState error={detail.error} title="Couldn’t read this version" onRetry={() => void detail.refetch()} />
      ) : (
        <dl className="grid gap-2 text-sm">
          {weight && (
            <Row term="What it takes">
              {WEIGHT_SENTENCES[weight]}
              {facts?.requirements && needsWebgl({ requirements: facts.requirements }) ? " Needs WebGL 2." : ""}
            </Row>
          )}
          {code && <Row term="Shader code">It has shader code of its own.</Row>}
          {facts?.presets && facts.presets.length > 0 && <Row term="Presets in it">{facts.presets.join(", ")}</Row>}
          {facts?.builtin && facts.builtin.length > 0 && <Row term="Uses from Sonara">{facts.builtin.join(", ")}</Row>}
          {facts?.notes && facts.notes.length > 0 && <Row term="To know">{facts.notes.map((n) => n.message).join(" ")}</Row>}
          <Row term="License">{detail.data?.license || entry.license || "Not given"}</Row>
          {entry.security_review && <Row term="Review">{entry.security_review.status === "reviewed" ? `Reviewed${entry.security_review.reviewed_at ? ` on ${formatDate(entry.security_review.reviewed_at)}` : ""}` : entry.security_review.status === "flagged" ? "Flagged by the registry" : "Not reviewed"}</Row>}
          {release?.released_at && <Row term="Released">{formatDate(release.released_at)}</Row>}
          {release?.notes && <Row term="What’s new">{release.notes}</Row>}
          {has && <Row term="You have">Version {has}</Row>}
        </dl>
      )}
      {compatible.length > 1 && (
        <div className="grid gap-1.5">
          <label htmlFor={`viz-version-${entry.id}`} className="text-sm font-medium">
            Version
          </label>
          <SelectField
            id={`viz-version-${entry.id}`}
            aria-invalid={undefined}
            aria-describedby={undefined}
            value={version}
            onValueChange={setVersion}
            options={compatible.map((r) => ({ value: r.version, label: r.version === entry.latest_compatible ? `${r.version} (newest)` : r.version }))}
          />
        </div>
      )}
      {!entry.compatible && <p className="text-sm text-muted-foreground">No version of it works with this server’s Sonara.</p>}
      <DialogFooter>
        {has && canEdit && (
          <Button variant="outline" onClick={() => setConfirm(true)} disabled={uninstall.isPending} data-testid="viz-community-uninstall">
            <Trash2 aria-hidden />
            Uninstall
          </Button>
        )}
        {openHref ? (
          <Button asChild>
            <Link href={openHref} onClick={onClose}>
              <Check aria-hidden />
              {installed?.collection_id ? "Open the collection" : "Show it"}
            </Link>
          </Button>
        ) : (
          action &&
          canEdit &&
          entry.compatible && (
            <Button onClick={() => install.mutate()} disabled={install.isPending || !detail.data?.can_apply} data-testid="viz-community-install">
              {has ? <RefreshCw aria-hidden /> : <Download aria-hidden />}
              {has && entry.update_available === version ? `Update to ${version}` : action}
            </Button>
          )
        )}
      </DialogFooter>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`Uninstall “${entry.name}”?`}
        description={entry.kind === "visualizer_collection" ? "The collection and the presets it brought go to the recycle bin, with your changes to them." : "The preset goes to the recycle bin, with your changes to it."}
        confirmLabel="Uninstall"
        destructive
        onConfirm={() => uninstall.mutate()}
      />
    </>
  );
}

function Row({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-0.5 sm:grid-cols-[8rem_1fr] sm:gap-3">
      <dt className="text-muted-foreground">{term}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}
