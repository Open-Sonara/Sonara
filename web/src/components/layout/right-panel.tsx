"use client";

import { useQuery } from "@tanstack/react-query";
import { Maximize2, X } from "lucide-react";
import Link from "next/link";
import { useRef, useState, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { LyricsPanel } from "@/components/player/lyrics-panel";
import { NowPlayingPanel } from "@/components/player/now-playing-panel";
import { QueueList } from "@/components/player/queue-list";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { TrackIdentifiersPanel, TrackVideosPanel } from "@/components/videos/track-videos";
import { ModulePanelView } from "@/components/modules/extension-surfaces";
import { useModuleItems } from "@/components/modules/use-extensions";
import { artistsApi, developerApi, radioApi } from "@/lib/api/endpoints";
import { useShown } from "@/lib/insights/use-shown";
import { playTracks } from "@/lib/library/play";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { formatRelativeTime } from "@/lib/utils/format";
import { useLayout } from "@/lib/workspace/use-workspace";
import { clamp, PANEL_BESIDE, RIGHT_WIDTH } from "@/lib/workspace/workspace";
import { usePlayerStore } from "@/stores/player-store";
import { useUiStore, type RightPanelTab } from "@/stores/ui-store";
import { ThemeAreaBackground } from "./theme-bridge";

export const PANEL_VIEWS: { value: RightPanelTab; label: string }[] = [
  { value: "now-playing", label: "Now Playing" },
  { value: "queue", label: "Queue" },
  { value: "lyrics", label: "Lyrics" },
  { value: "video", label: "Music video" },
  { value: "details", label: "Track details" },
  { value: "artist", label: "Artist" },
  { value: "related", label: "Related tracks" },
  { value: "history", label: "Listening history" },
];

function useCurrentTrack() {
  return usePlayerStore((s) => s.queue[s.index]?.track ?? null);
}

function NothingPlaying() {
  return <p className="text-sm text-muted-foreground">Play something to see it here.</p>;
}

function DetailsView() {
  const track = useCurrentTrack();
  if (!track) return <NothingPlaying />;
  return (
    <div className="grid gap-4" data-testid="panel-details">
      <dl className="grid gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted-foreground">Title</dt>
        <dd className="break-words">{track.title}</dd>
        <dt className="text-muted-foreground">Artists</dt>
        <dd>{track.artists.map((a) => a.name).join(", ") || "—"}</dd>
        {track.album && (
          <>
            <dt className="text-muted-foreground">Album</dt>
            <dd>
              <Link href={`/albums/${track.album.id}`} className="underline-offset-4 hover:underline">
                {track.album.title}
              </Link>
            </dd>
          </>
        )}
      </dl>
      <TrackIdentifiersPanel trackId={track.id} />
    </div>
  );
}

function ArtistView() {
  const track = useCurrentTrack();
  const id = track?.artists[0]?.id;
  const artist = useQuery({ queryKey: ["artists", "detail", id, "panel"], queryFn: () => artistsApi.get(id!), enabled: Boolean(id) });
  if (!track || !id) return <NothingPlaying />;
  if (artist.isPending) return <Skeleton className="h-32" />;
  if (artist.isError) return <p className="text-sm text-muted-foreground">Couldn’t load the artist.</p>;
  return (
    <div className="grid gap-2" data-testid="panel-artist">
      <Link href={`/artists/${id}`} className="text-lg font-semibold underline-offset-4 hover:underline">
        {artist.data.name}
      </Link>
      <p className="text-sm whitespace-pre-line text-muted-foreground">{artist.data.biography || "No biography yet."}</p>
    </div>
  );
}

function RelatedView() {
  const track = useCurrentTrack();
  const related = useQuery({ queryKey: ["radio", "panel", track?.id], queryFn: () => radioApi.track(track!.id, [], 12, "related"), enabled: Boolean(track) });
  const shown = useShown("related", track ? `track:${track.id}` : null, related.data);
  if (!track) return <NothingPlaying />;
  if (related.isPending) return <Skeleton className="h-40" />;
  const tracks = related.data?.tracks ?? [];
  if (tracks.length === 0) return <p className="text-sm text-muted-foreground">Nothing similar found in your library yet.</p>;
  return (
    <ol ref={shown} className="grid gap-1" data-testid="panel-related">
      {tracks.map((t, i) => (
        <li key={t.id}>
          <button type="button" className="grid w-full min-w-0 rounded-lg px-2 py-1.5 text-left outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring" onClick={() => playTracks(tracks, i, { source: { kind: "related", ref: `track:${track.id}` } })}>
            <span className="truncate text-sm font-medium">{t.title}</span>
            <span className="truncate text-xs text-muted-foreground">{t.artists.map((a) => a.name).join(", ")}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}

function HistoryView() {
  const history = useQuery({ queryKey: ["me", "recently-played", "panel"], queryFn: () => developerApi.recentlyPlayed(20) });
  if (history.isPending) return <Skeleton className="h-40" />;
  const items = history.data?.items ?? [];
  if (items.length === 0) return <p className="text-sm text-muted-foreground">Nothing played yet (or history is turned off).</p>;
  return (
    <ol className="grid gap-1" data-testid="panel-history">
      {items.map((item, i) => (
        <li key={`${item.played_at}-${i}`} className="grid min-w-0 px-2 py-1">
          <span className="truncate text-sm font-medium">{item.track?.title ?? "A removed track"}</span>
          <span className="truncate text-xs text-muted-foreground">
            {[item.track?.artists?.map((a) => a.name).join(", "), formatRelativeTime(item.played_at)].filter(Boolean).join(" · ")}
          </span>
        </li>
      ))}
    </ol>
  );
}

function VideoView() {
  const track = useCurrentTrack();
  if (!track) return <NothingPlaying />;
  return <TrackVideosPanel trackId={track.id} />;
}

function PanelBody() {
  const tab = useUiStore((s) => s.rightPanelTab);
  const modulePanel = useUiStore((s) => s.rightPanelModule);
  const openRightPanel = useUiStore((s) => s.openRightPanel);
  const openModulePanel = useUiStore((s) => s.openModulePanel);
  const modulePanels = useModuleItems("right_panels");
  const value = tab === "module" ? `module:${modulePanel ?? ""}` : tab;
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <Select value={value} onValueChange={(v) => (v.startsWith("module:") ? openModulePanel(v.slice(7)) : openRightPanel(v as RightPanelTab))}>
        <SelectTrigger className="w-full" aria-label="Panel view" data-testid="panel-view">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {PANEL_VIEWS.map((v) => (
            <SelectItem key={v.value} value={v.value}>
              {v.label}
            </SelectItem>
          ))}
          {modulePanels.map(({ module, item }) => (
            <SelectItem key={`${module.id}:${item.id}`} value={`module:${module.id}:${item.id}`}>
              {item.title} · {module.name}
            </SelectItem>
          ))}
          {tab === "module" && !modulePanels.some(({ module, item }) => `${module.id}:${item.id}` === modulePanel) && <SelectItem value={value}>Module panel (unavailable)</SelectItem>}
        </SelectContent>
      </Select>
      <div className="scrollbar-thin min-h-0 flex-1 overflow-y-auto" data-testid={`panel-${tab}`}>
        {tab === "now-playing" ? (
          <NowPlayingPanel />
        ) : tab === "queue" ? (
          <QueueList />
        ) : tab === "lyrics" ? (
          <div className="grid gap-2">
            <Button asChild variant="ghost" size="sm" className="justify-self-end">
              <Link href="/lyrics">
                <Maximize2 aria-hidden /> Full view
              </Link>
            </Button>
            <LyricsPanel />
          </div>
        ) : tab === "video" ? (
          <VideoView />
        ) : tab === "details" ? (
          <DetailsView />
        ) : tab === "artist" ? (
          <ArtistView />
        ) : tab === "related" ? (
          <RelatedView />
        ) : tab === "module" ? (
          <ModulePanelView panelKey={modulePanel} />
        ) : (
          <HistoryView />
        )}
      </div>
    </div>
  );
}

/** The panel over the page, where there is no room beside it: only when it's asked for there. */
function PanelSheet() {
  const open = useUiStore((s) => s.rightPanelOpen);
  const close = useUiStore((s) => s.closeRightPanel);
  const isPhone = useMediaQuery("(max-width: 767px)");
  // Still open from beside the page, as when the window gets narrow: WorkspaceSync closes it, and it isn't shown until then.
  const [left, setLeft] = useState(open);
  if (left && !open) setLeft(false);
  return (
    <Sheet open={open && !left && !isPhone} onOpenChange={(next) => !next && close()}>
      <SheetContent side="right" className="w-full gap-3 p-4 sm:max-w-sm">
        <SheetHeader className="p-0">
          <SheetTitle>Side panel</SheetTitle>
          <SheetDescription className="sr-only">Now playing, queue, lyrics and more about the playing track</SheetDescription>
        </SheetHeader>
        <PanelBody />
      </SheetContent>
    </Sheet>
  );
}

/** The optional right panel: inline and resizable on wide screens, a sheet on medium ones; phones use the full-screen player. */
export function RightPanel() {
  const open = useUiStore((s) => s.rightPanelOpen);
  const close = useUiStore((s) => s.closeRightPanel);
  const isWide = useMediaQuery(PANEL_BESIDE);
  const { layout, update } = useLayout();
  const [width, setWidth] = useState<number | null>(null);
  const drag = useRef<{ x: number; w: number } | null>(null);

  if (isWide) {
    if (!open) return null;
    const shown = width ?? layout.right.width;
    const onDown = (e: ReactPointerEvent<HTMLDivElement>) => {
      e.currentTarget.setPointerCapture(e.pointerId);
      drag.current = { x: e.clientX, w: layout.right.width };
    };
    const onMove = (e: ReactPointerEvent<HTMLDivElement>) => drag.current && setWidth(clamp(drag.current.w - (e.clientX - drag.current.x), RIGHT_WIDTH.min, RIGHT_WIDTH.max));
    const onUp = () => {
      if (drag.current && width !== null) update({ right: { width } }, { delay: 0 });
      drag.current = null;
      setWidth(null);
    };
    const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
      const delta = e.key === "ArrowLeft" ? 16 : e.key === "ArrowRight" ? -16 : 0;
      if (!delta) return;
      e.preventDefault();
      update({ right: { width: clamp(layout.right.width + delta, RIGHT_WIDTH.min, RIGHT_WIDTH.max) } });
    };
    return (
      <aside aria-label="Side panel" className="relative isolate flex shrink-0 flex-col gap-3 border-l border-sidebar-border bg-[var(--panel-bg)] p-4" style={{ width: shown }} data-testid="right-panel">
        <ThemeAreaBackground area="panel" />
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize the side panel"
          aria-valuemin={RIGHT_WIDTH.min}
          aria-valuemax={RIGHT_WIDTH.max}
          aria-valuenow={shown}
          tabIndex={0}
          onPointerDown={onDown}
          onPointerMove={onMove}
          onPointerUp={onUp}
          onPointerCancel={onUp}
          onKeyDown={onKey}
          className="absolute inset-y-0 -left-1 z-10 w-2 cursor-col-resize outline-none hover:bg-brand/30 focus-visible:bg-brand/50"
        />
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">Side panel</h2>
          <Button variant="ghost" size="icon-sm" aria-label="Close panel" onClick={close}>
            <X aria-hidden />
          </Button>
        </div>
        <PanelBody />
      </aside>
    );
  }

  return <PanelSheet />;
}
