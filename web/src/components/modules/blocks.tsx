"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, ExternalLink, Info, Play, Puzzle, XCircle } from "lucide-react";
import Link from "next/link";
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { AlbumCard, ArtistCard } from "@/components/library/cards";
import { TrackList } from "@/components/library/track-list";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { albumsApi, artistsApi, modulesApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { Album, ApiTrack, Artist, ModulePageAction, UiBlock, UiInnerBlock, UiTone } from "@/lib/api/types";
import { PlaySourceScope } from "@/components/library/play-source-scope";
import { playTracks } from "@/lib/library/play";
import { blockEntityIds, blockTrackIds, knownBlocks, linkTarget, progressPercent } from "@/lib/modules/modules";
import { ToneBadge } from "@/components/ui/tone-badge";
import { cn } from "@/lib/utils";
import { requestModuleAction } from "./action-store";
import { useModuleItems } from "./use-extensions";

export { ToneBadge } from "@/components/ui/tone-badge";

/** A module link: https opens in a new tab, Sonara paths route inside the app, anything else is plain text. */
export function ModuleLink({ href, children, className }: { href: string | null | undefined; children: ReactNode; className?: string }) {
  const target = linkTarget(href);
  if (!target) return <span className={className}>{children}</span>;
  if (target.kind === "internal")
    return (
      <Link href={target.href} className={cn("underline-offset-4 hover:underline", className)}>
        {children}
      </Link>
    );
  return (
    <a href={target.href} target="_blank" rel="noopener noreferrer" className={cn("inline-flex items-center gap-1 underline-offset-4 hover:underline", className)}>
      {children}
      <ExternalLink className="size-3.5 shrink-0" aria-hidden />
      <span className="sr-only">(opens in a new tab)</span>
    </a>
  );
}

function useBlockTracks(blocks: UiBlock[]) {
  const ids = blockTrackIds(blocks);
  const query = useQuery({ queryKey: ["tracks", "ids", ids], queryFn: () => tracksApi.byIds(ids), enabled: ids.length > 0, staleTime: 60_000 });
  const byId = new Map((query.data?.items ?? []).map((t) => [t.id, t]));
  return { byId, pending: ids.length > 0 && query.isPending };
}

/**
 * Albums and artists shown as Sonara's own cards. There is no endpoint that returns several albums (or artists) by
 * id, so each is loaded on its own (and shared with the album and artist pages' cache).
 */
function useBlockEntities(blocks: UiBlock[]) {
  const albumIds = blockEntityIds(blocks, "albums");
  const artistIds = blockEntityIds(blocks, "artists");
  // One request each (GET /albums?ids=, GET /artists?ids=: up to 50, in the given order; unknown ids left out).
  const albums = useQuery({ queryKey: ["albums", "ids", albumIds], queryFn: () => albumsApi.byIds(albumIds), enabled: albumIds.length > 0, staleTime: 60_000, retry: false });
  const artists = useQuery({ queryKey: ["artists", "ids", artistIds], queryFn: () => artistsApi.byIds(artistIds), enabled: artistIds.length > 0, staleTime: 60_000, retry: false });
  const albumsFound = new Map((albums.data?.items ?? []).map((a) => [a.id, a]));
  const artistsFound = new Map((artists.data?.items ?? []).map((a) => [a.id, a]));
  const albumById = new Map<string, { album: Album | null; pending: boolean }>(albumIds.map((id) => [id, { album: albumsFound.get(id) ?? null, pending: albums.isPending && albumIds.length > 0 }]));
  const artistById = new Map<string, { artist: Artist | null; pending: boolean }>(artistIds.map((id) => [id, { artist: artistsFound.get(id) ?? null, pending: artists.isPending && artistIds.length > 0 }]));
  return { albumById, artistById };
}

const CALLOUT_TONES: Record<UiTone, { box: string; icon: typeof Info; label: string; iconClass: string }> = {
  neutral: { box: "border-border bg-muted/40", icon: Info, label: "Note", iconClass: "text-muted-foreground" },
  good: { box: "border-success/40 bg-success/10", icon: CheckCircle2, label: "Good", iconClass: "text-success" },
  warning: { box: "border-warning/40 bg-warning/10", icon: AlertTriangle, label: "Warning", iconClass: "text-warning" },
  bad: { box: "border-destructive/40 bg-destructive/10", icon: XCircle, label: "Problem", iconClass: "text-destructive" },
};

/** Cards in as many columns as the space they're in allows (slots and panels can be narrow). */
const ENTITY_GRID = "grid grid-cols-2 gap-x-4 gap-y-6 @md:grid-cols-3 @2xl:grid-cols-4 @4xl:grid-cols-5";

interface BlockContext {
  moduleId: string;
  moduleName: string;
  headingLevel: 2 | 3;
  byId: Map<string, ApiTrack>;
  tracksPending: boolean;
  albumById: Map<string, { album: Album | null; pending: boolean }>;
  artistById: Map<string, { artist: Artist | null; pending: boolean }>;
  /** A declared page action (buttons and inputs run these), or null; `declared` also counts import providers. */
  action: (name: string) => { declared: boolean; page: ModulePageAction | null };
}

/** A text field and a button that run one of the module's page actions with what was typed, showing the answer. */
function InputBlock({ block, ctx }: { block: Extract<UiInnerBlock, { type: "input" }>; ctx: BlockContext }) {
  const id = useId();
  const [value, setValue] = useState(block.value ?? "");
  const [confirming, setConfirming] = useState(false);
  const { declared, page } = ctx.action(block.action);
  const run = useMutation({ mutationFn: (v: string) => modulesApi.action(ctx.moduleId, block.action, { value: v }) });
  const send = () => run.mutateAsync(value.trim());
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!value.trim() || !declared) return;
    if (page?.confirm || page?.destructive) setConfirming(true);
    else void send().catch(() => undefined);
  };
  const label = block.placeholder || block.button;
  return (
    <div className="grid min-w-0 gap-2" data-testid="module-input">
      <form onSubmit={submit} className="flex min-w-0 flex-wrap gap-2">
        <Input
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={block.placeholder || undefined}
          aria-label={label}
          aria-describedby={declared ? undefined : `${id}-hint`}
          maxLength={2000}
          className="min-w-0 flex-1 basis-48"
        />
        <Button type="submit" variant={page?.destructive ? "destructive" : "outline"} disabled={!declared || run.isPending || !value.trim()}>
          <Puzzle aria-hidden /> {run.isPending ? "Sending…" : block.button}
        </Button>
      </form>
      {!declared && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {ctx.moduleName} doesn’t declare this action.
        </p>
      )}
      {run.isError && (
        <p role="alert" className="text-sm text-destructive">
          {isApiError(run.error) && run.error.code === "module_unavailable" ? `${ctx.moduleName} is unavailable.` : errorMessage(run.error, `${block.button} didn’t work.`)}
        </p>
      )}
      {run.isSuccess && (
        <div className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="module-input-result">
          <p role="status" className="text-sm">
            {run.data.message || "Done."}
          </p>
          {run.data.blocks.length > 0 && <ModuleBlocks moduleId={ctx.moduleId} moduleName={ctx.moduleName} blocks={run.data.blocks} headingLevel={3} />}
        </div>
      )}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={block.button}
        description={page?.confirm ?? `Run “${block.button}” from ${ctx.moduleName}?`}
        confirmLabel={block.button}
        destructive={page?.destructive}
        onConfirm={async () => {
          await send();
        }}
      />
    </div>
  );
}

function renderBlock(b: UiBlock, i: number, ctx: BlockContext): ReactNode {
  const H = ctx.headingLevel === 2 ? "h2" : "h3";
  switch (b.type) {
    case "heading":
      return (
        <H key={i} className="text-base font-semibold tracking-tight text-balance break-words">
          {b.text}
        </H>
      );
    case "text":
      return (
        <p key={i} className="text-sm whitespace-pre-line text-pretty break-words">
          {b.text}
        </p>
      );
    case "stats":
      return (
        <dl key={i} className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {b.items.map((s, j) => (
            <div key={j} className="grid min-w-0 gap-0.5 rounded-xl border bg-background/40 p-3">
              <dt className="truncate text-xs text-muted-foreground">{s.label}</dt>
              <dd className="truncate text-xl font-semibold tabular-nums">{s.value}</dd>
              {s.hint && <dd className="truncate text-xs text-muted-foreground">{s.hint}</dd>}
            </div>
          ))}
        </dl>
      );
    case "list":
      return (
        <ul key={i} className="grid gap-1">
          {b.items.map((item, j) => {
            const track = item.track_id ? ctx.byId.get(item.track_id) : undefined;
            return (
              <li key={j} className="flex min-w-0 items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-accent/40">
                {track && (
                  <Button size="icon-sm" variant="ghost" aria-label={`Play ${track.title}`} onClick={() => playTracks([track], 0, { source: { kind: "module" } })}>
                    <Play aria-hidden />
                  </Button>
                )}
                <span className="grid min-w-0 flex-1">
                  <ModuleLink href={item.href} className="truncate text-sm font-medium">
                    {item.title}
                  </ModuleLink>
                  {item.subtitle && <span className="truncate text-xs text-muted-foreground">{item.subtitle}</span>}
                </span>
                {item.badge && <ToneBadge tone="neutral">{item.badge}</ToneBadge>}
              </li>
            );
          })}
        </ul>
      );
    case "table":
      return (
        <div key={i} className="min-w-0 overflow-x-auto rounded-xl border [contain:paint]" role="region" aria-label={b.columns.join(", ") || "Table"} tabIndex={0}>
          <table className="w-full text-sm">
            <thead className="bg-muted/50 text-left text-xs">
              <tr>
                {b.columns.map((c, j) => (
                  <th key={j} scope="col" className="px-3 py-2 font-medium">
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {b.rows.map((row, j) => (
                <tr key={j} className="border-t">
                  {row.map((cell, k) => (
                    <td key={k} className="px-3 py-2 break-words">
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "tracks": {
      const tracks = b.track_ids.map((id) => ctx.byId.get(id)).filter((t): t is ApiTrack => Boolean(t));
      if (ctx.tracksPending) return <Skeleton key={i} className="h-24" />;
      if (tracks.length === 0) return null;
      return <TrackList key={i} tracks={tracks} context={{ type: "module", id: ctx.moduleId }} label={`Tracks from ${ctx.moduleName}`} showArtwork numbering="index" selectable={false} />;
    }
    case "badge":
      return (
        <div key={i}>
          <ToneBadge tone={b.tone ?? "neutral"}>{b.text}</ToneBadge>
        </div>
      );
    case "link":
      return (
        <div key={i}>
          <ModuleLink href={b.href} className="text-sm font-medium text-brand-text">
            {b.text}
          </ModuleLink>
        </div>
      );
    case "button": {
      const { declared, page } = ctx.action(b.action);
      if (!declared)
        return (
          <div key={i} className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="outline" disabled aria-describedby={`block-${i}-hint`}>
              <Puzzle aria-hidden /> {b.text}
            </Button>
            <span id={`block-${i}-hint`} className="text-xs text-muted-foreground">
              {ctx.moduleName} doesn’t declare this action.
            </span>
          </div>
        );
      return (
        <div key={i}>
          <Button
            size="sm"
            variant={page?.destructive ? "destructive" : "outline"}
            onClick={() => requestModuleAction({ moduleId: ctx.moduleId, moduleName: ctx.moduleName, action: b.action, title: b.text, confirm: page?.confirm, destructive: page?.destructive })}
          >
            <Puzzle aria-hidden /> {b.text}
          </Button>
        </div>
      );
    }
    case "divider":
      return <hr key={i} className="border-border" />;
    case "chips":
      return (
        <ul key={i} className="flex min-w-0 flex-wrap gap-1.5" data-testid="module-chips">
          {b.items.map((chip, j) => (
            <li key={j} className="min-w-0">
              <ModuleLink href={chip.href} className="inline-flex max-w-full items-center truncate rounded-full border bg-background/40 px-2.5 py-0.5 text-xs font-medium">
                {chip.text}
              </ModuleLink>
            </li>
          ))}
        </ul>
      );
    case "properties":
      return (
        <dl key={i} className="grid min-w-0 gap-x-4 gap-y-1.5 text-sm sm:grid-cols-[minmax(0,12rem)_1fr]" data-testid="module-properties">
          {b.items.map((p, j) => (
            <div key={j} className="contents">
              <dt className="text-muted-foreground break-words">{p.label}</dt>
              <dd className="min-w-0 break-words">{p.href ? <ModuleLink href={p.href}>{p.value}</ModuleLink> : p.value}</dd>
            </div>
          ))}
        </dl>
      );
    case "progress": {
      const percent = progressPercent(b.value, b.max);
      const text = b.hint ?? `${b.value} of ${b.max}`;
      return (
        <div key={i} className="grid min-w-0 gap-1.5" data-testid="module-progress">
          <div className="flex min-w-0 items-baseline justify-between gap-2 text-sm">
            <span className="min-w-0 truncate font-medium">{b.label}</span>
            <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{percent}%</span>
          </div>
          <Progress value={percent} aria-label={b.label} getValueLabel={() => `${percent}%: ${text}`} className="h-2" />
          {b.hint && <p className="text-xs text-muted-foreground">{b.hint}</p>}
        </div>
      );
    }
    case "callout": {
      const tone = CALLOUT_TONES[b.tone ?? "neutral"] ?? CALLOUT_TONES.neutral;
      const Icon = tone.icon;
      return (
        <aside key={i} role="note" aria-label={b.title ?? tone.label} className={cn("flex min-w-0 items-start gap-2.5 rounded-xl border p-3 text-sm", tone.box)} data-testid="module-callout" data-tone={b.tone ?? "neutral"}>
          <Icon className={cn("mt-0.5 size-4 shrink-0", tone.iconClass)} aria-hidden />
          <div className="grid min-w-0 gap-0.5">
            {b.title ? <p className="font-medium break-words">{b.title}</p> : <span className="sr-only">{tone.label}:</span>}
            <p className="whitespace-pre-line text-pretty break-words">{b.text}</p>
          </div>
        </aside>
      );
    }
    case "albums": {
      const entries = b.album_ids.map((id) => ctx.albumById.get(id)).filter(Boolean) as { album: Album | null; pending: boolean }[];
      if (entries.some((e) => e.pending)) return <Skeleton key={i} className="h-40" />;
      const albums = entries.map((e) => e.album).filter((a): a is Album => Boolean(a));
      if (albums.length === 0) return null;
      return (
        <div key={i} className="@container min-w-0" data-testid="module-albums">
          <div className={ENTITY_GRID}>
            {albums.map((a) => (
              <AlbumCard key={a.id} album={a} />
            ))}
          </div>
        </div>
      );
    }
    case "artists": {
      const entries = b.artist_ids.map((id) => ctx.artistById.get(id)).filter(Boolean) as { artist: Artist | null; pending: boolean }[];
      if (entries.some((e) => e.pending)) return <Skeleton key={i} className="h-40" />;
      const artists = entries.map((e) => e.artist).filter((a): a is Artist => Boolean(a));
      if (artists.length === 0) return null;
      return (
        <div key={i} className="@container min-w-0" data-testid="module-artists">
          <div className={ENTITY_GRID}>
            {artists.map((a) => (
              <ArtistCard key={a.id} artist={a} />
            ))}
          </div>
        </div>
      );
    }
    case "input":
      return <InputBlock key={i} block={b} ctx={ctx} />;
    case "columns":
      return (
        <div key={i} className="@container min-w-0" data-testid="module-columns">
          <div className={cn("grid min-w-0 gap-4", b.columns.length === 3 ? "@3xl:grid-cols-3" : "@xl:grid-cols-2")}>
            {b.columns.map((column, j) => (
              <div key={j} className="grid min-w-0 content-start gap-3" data-testid="module-column">
                {column.map((inner, k) => renderBlock(inner, k, ctx))}
              </div>
            ))}
          </div>
        </div>
      );
    default:
      return null;
  }
}

/**
 * Draws a module's declarative blocks. Text is always text (never HTML), unknown block types are skipped, links
 * are https (new tab) or Sonara paths, tracks, albums and artists come from the library, and buttons and inputs run
 * the module's declared actions. `only` limits what's drawn (the player bar's small slot takes badges, links and
 * buttons); other blocks are left out.
 */
export function ModuleBlocks({
  moduleId,
  moduleName,
  blocks,
  headingLevel = 2,
  only,
}: {
  moduleId: string;
  moduleName: string;
  blocks: unknown;
  headingLevel?: 2 | 3;
  only?: readonly UiBlock["type"][];
}) {
  const known = knownBlocks(blocks).filter((b) => !only || only.includes(b.type));
  const { byId, pending } = useBlockTracks(known);
  const { albumById, artistById } = useBlockEntities(known);
  // Buttons and inputs run the module's page actions (or an import provider); anything else is shown, but disabled.
  const pageActions = useModuleItems("page_actions").filter((x) => x.module.id === moduleId);
  const importProviders = useModuleItems("import_providers").filter((x) => x.module.id === moduleId);
  const ctx: BlockContext = {
    moduleId,
    moduleName,
    headingLevel,
    byId,
    tracksPending: pending,
    albumById,
    artistById,
    action: (name) => {
      const page = pageActions.find((x) => x.item.action === name)?.item ?? null;
      return { page, declared: Boolean(page) || importProviders.some((x) => x.item.action === name) };
    },
  };
  return (
    <PlaySourceScope source={{ kind: "module" }}>
      <div className="grid min-w-0 gap-3" data-testid="module-blocks">
        {known.map((b, i) => renderBlock(b, i, ctx))}
      </div>
    </PlaySourceScope>
  );
}

/** What to say when a module page can't be loaded. */
export function moduleProblem(error: unknown, moduleName: string): string {
  if (isApiError(error) && error.code === "module_unavailable") return `${moduleName} is unavailable.`;
  if (isApiError(error) && error.status === 404) return "This page isn’t available any more.";
  if (isApiError(error) && error.status === 403) return "You don’t have permission to see this.";
  return `${moduleName} is unavailable.`;
}

/** Fetches a page, card or panel from a module and draws it, refreshing as the module asks. */
export function ModuleSource({
  moduleId,
  moduleName,
  source,
  refreshS,
  headingLevel = 3,
  onTitle,
}: {
  moduleId: string;
  moduleName: string;
  source: string;
  refreshS?: number | null;
  headingLevel?: 2 | 3;
  onTitle?: (title: string | null) => ReactNode;
}) {
  const page = useQuery({
    queryKey: ["modules", "ui", moduleId, source],
    queryFn: ({ signal }) => modulesApi.ui(moduleId, source, signal),
    retry: false,
    refetchInterval: (q) => {
      const s = q.state.data?.refresh_s ?? refreshS;
      return s && s >= 30 ? s * 1000 : false;
    },
  });
  if (page.isPending) return <Skeleton className="h-24" />;
  if (page.isError)
    return (
      <p role="status" className="rounded-xl border border-dashed p-3 text-sm text-muted-foreground" data-testid="module-unavailable">
        {moduleProblem(page.error, moduleName)}
      </p>
    );
  return (
    <>
      {onTitle?.(page.data.title ?? null)}
      <ModuleBlocks moduleId={moduleId} moduleName={moduleName} blocks={page.data.blocks} headingLevel={headingLevel} />
    </>
  );
}
