"use client";

import { useQuery } from "@tanstack/react-query";
import { ExternalLink, Play, Puzzle } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { TrackList } from "@/components/library/track-list";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { modulesApi, tracksApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import type { ApiTrack, UiBlock } from "@/lib/api/types";
import { playTracks } from "@/lib/library/play";
import { blockTrackIds, knownBlocks, linkTarget, type Tone } from "@/lib/modules/modules";
import { cn } from "@/lib/utils";
import { requestModuleAction } from "./action-store";
import { useModuleItems } from "./use-extensions";

const TONES: Record<Tone, string> = {
  good: "border-success/40 bg-success/10 text-success",
  warning: "border-warning/40 bg-warning/10 text-warning",
  bad: "border-destructive/40 bg-destructive/10 text-destructive",
  neutral: "border-border bg-muted text-muted-foreground",
};

export function ToneBadge({ tone, children, className }: { tone: Tone; children: ReactNode; className?: string }) {
  return <span className={cn("inline-flex items-center rounded-full border px-2 py-px text-xs font-medium", TONES[tone], className)}>{children}</span>;
}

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
 * Draws a module's declarative blocks. Text is always text (never HTML), unknown block types are skipped, links
 * are https (new tab) or Sonara paths, tracks come from the library, and buttons run the module's declared actions.
 */
export function ModuleBlocks({ moduleId, moduleName, blocks, headingLevel = 2 }: { moduleId: string; moduleName: string; blocks: unknown; headingLevel?: 2 | 3 }) {
  const known = knownBlocks(blocks);
  const { byId, pending } = useBlockTracks(known);
  // Buttons run the module's page actions (or an import provider); anything else is shown, but disabled.
  const pageActions = useModuleItems("page_actions").filter((x) => x.module.id === moduleId);
  const importProviders = useModuleItems("import_providers").filter((x) => x.module.id === moduleId);
  const H = headingLevel === 2 ? "h2" : "h3";
  return (
    <div className="grid min-w-0 gap-3" data-testid="module-blocks">
      {known.map((b, i) => {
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
                  const track = item.track_id ? byId.get(item.track_id) : undefined;
                  return (
                    <li key={j} className="flex min-w-0 items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-accent/40">
                      {track && (
                        <Button size="icon-sm" variant="ghost" aria-label={`Play ${track.title}`} onClick={() => playTracks([track])}>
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
            const tracks = b.track_ids.map((id) => byId.get(id)).filter((t): t is ApiTrack => Boolean(t));
            if (pending) return <Skeleton key={i} className="h-24" />;
            if (tracks.length === 0) return null;
            return <TrackList key={i} tracks={tracks} context={{ type: "module", id: moduleId }} label={`Tracks from ${moduleName}`} showArtwork numbering="index" selectable={false} />;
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
            const page = pageActions.find((x) => x.item.action === b.action)?.item;
            const declared = Boolean(page) || importProviders.some((x) => x.item.action === b.action);
            if (!declared)
              return (
                <div key={i} className="flex flex-wrap items-center gap-2">
                  <Button size="sm" variant="outline" disabled aria-describedby={`block-${i}-hint`}>
                    <Puzzle aria-hidden /> {b.text}
                  </Button>
                  <span id={`block-${i}-hint`} className="text-xs text-muted-foreground">
                    {moduleName} doesn’t declare this action.
                  </span>
                </div>
              );
            return (
              <div key={i}>
                <Button size="sm" variant={page?.destructive ? "destructive" : "outline"} onClick={() => requestModuleAction({ moduleId, moduleName, action: b.action, title: b.text, confirm: page?.confirm, destructive: page?.destructive })}>
                  <Puzzle aria-hidden /> {b.text}
                </Button>
              </div>
            );
          }
          case "divider":
            return <hr key={i} className="border-border" />;
          default:
            return null;
        }
      })}
    </div>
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
