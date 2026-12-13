"use client";

/**
 * Sonara Time Machine (Phase 41), W2: one playlist's earlier versions (`/time-machine/playlists/[id]`). A time slider
 * over its versions (oldest to now: each is "from the previous change until this one"; the oldest kept began at a time
 * Sonara doesn't know), or the playlist as it was on a date. A version shows its entries in order (tracks deleted since
 * stay as references with their names), plays like any list, can be saved as a new playlist (empty slots kept for
 * tracks that are gone) and compared with the playlist now. The original is never changed here: restoring a version is
 * Sonara Vault's own flow, linked. Also what was removed over time. Needs `vault.use`.
 */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { CalendarDays, GitCompare, History, ListMusic } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Slider } from "@/components/ui/slider";
import { EmptyState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToneBadge } from "@/components/ui/tone-badge";
import { CompareView } from "@/components/vault/recovery/revision-list";
import { useVaultAccess, VaultAccessNeeded } from "@/components/vault/recovery/shared";
import { isApiError } from "@/lib/api/errors";
import { retryUnlessDisabled } from "@/lib/timemachine/api";
import { countLabel } from "@/lib/timemachine/format";
import {
  chronological,
  historicalPlaylistKeys,
  historicalPlaylistsApi,
  NOT_THERE_TEXT,
  PAGE_SIZE,
  REVISIONS_START,
  stepText,
  versionKey,
  versionLabel,
  versionSpan,
  versionValueText,
  vaultRevisionsHref,
  type PlaylistAt,
  type PlaylistHead,
  type PlaylistVersion,
  type VersionContent,
} from "@/lib/timemachine/playlists";
import { formatDate, formatDateTime } from "@/lib/utils/format";
import { revisionKeys, revisionsApi } from "@/lib/vault/revisions";
import { CoverageNote } from "../shared/coverage-note";
import { ItemActions } from "../shared/item-actions";
import { ItemList } from "../shared/item-list";
import { LoadError, MoreButton, Notes, SectionHeading } from "../w2/common";

type Target = { mode: "version"; version: PlaylistVersion } | { mode: "date"; date: string };

function nextPage(pages: readonly { total: number; items: unknown[] }[]): number | undefined {
  const last = pages[pages.length - 1];
  const loaded = pages.length * PAGE_SIZE;
  return last && last.items.length > 0 && loaded < last.total ? loaded : undefined;
}

function useContent(head: PlaylistHead, target: Target, now: string) {
  let key: readonly unknown[];
  let fetch: (offset: number) => Promise<VersionContent | PlaylistAt>;
  if (target.mode === "date") {
    key = historicalPlaylistKeys.at(head.id, `date:${target.date}`);
    fetch = (offset) => historicalPlaylistsApi.at(head.id, { date: target.date }, offset);
  } else if (target.version.id) {
    const rid = target.version.id;
    key = historicalPlaylistKeys.version(head.id, rid);
    fetch = (offset) => historicalPlaylistsApi.versionItems(head.id, rid, offset);
  } else if (target.version.kind === "deleted" && head.deleted_at) {
    // the recycle bin's copy: the newest state just before the playlist was deleted
    const at = new Date(Date.parse(head.deleted_at) - 1000).toISOString();
    key = historicalPlaylistKeys.at(head.id, `deleted:${at}`);
    fetch = (offset) => historicalPlaylistsApi.at(head.id, { at }, offset);
  } else {
    key = historicalPlaylistKeys.at(head.id, `now:${now}`);
    fetch = (offset) => historicalPlaylistsApi.at(head.id, { at: now }, offset);
  }
  return useInfiniteQuery({
    queryKey: key,
    queryFn: ({ pageParam }) => fetch(pageParam),
    initialPageParam: 0,
    getNextPageParam: (_last, pages) => nextPage(pages),
    retry: retryUnlessDisabled,
  });
}

function CompareWithNow({ version, head }: { version: PlaylistVersion; head: PlaylistHead }) {
  const [open, setOpen] = useState(false);
  const compare = useQuery({ queryKey: revisionKeys.compare(version.id as string, null), queryFn: () => revisionsApi.compare(version.id as string, null), enabled: open });
  if (!version.id || head.deleted) return null;
  return (
    <div className="grid min-w-0 gap-2">
      <Button variant="outline" className="justify-self-start" onClick={() => setOpen((o) => !o)} aria-expanded={open} data-testid="timemachine-playlist-compare">
        <GitCompare aria-hidden /> {open ? "Hide the comparison" : "Compare with the playlist now"}
      </Button>
      {open &&
        (compare.isPending ? (
          <ListSkeleton rows={2} />
        ) : compare.isError ? (
          <LoadError error={compare.error} title="Couldn’t compare" />
        ) : (
          <CompareView data={compare.data} beforeLabel={versionLabel(version)} afterLabel="The playlist now" />
        ))}
    </div>
  );
}

function Content({ head, target, now }: { head: PlaylistHead; target: Target; now: string }) {
  const content = useContent(head, target, now);
  const pages = content.data?.pages;
  const first = pages?.[0];
  const items = useMemo(() => pages?.flatMap((p) => p.items) ?? [], [pages]);
  if (content.isPending) {
    return (
      <LoadingRegion label="Loading this version">
        <ListSkeleton rows={5} />
      </LoadingRegion>
    );
  }
  if (content.isError) return <LoadError error={content.error} title="Couldn’t load this version" onRetry={() => void content.refetch()} />;
  if (!first) return null;
  const at = "exists" in first ? (first as PlaylistAt) : null;
  if (at && !at.exists) return <EmptyState icon={CalendarDays} title={at.reason ? NOT_THERE_TEXT[at.reason] : "It didn’t exist then."} />;
  const version = first.version ?? (target.mode === "version" ? target.version : null);
  const revisionId = version?.id ?? null;
  const name = version?.name || head.name;
  const contextId = `playlist-version:${head.id}:${revisionId ?? version?.kind ?? "date"}`;
  const label = version ? versionLabel(version) : "This version";
  return (
    <div className="grid min-w-0 gap-3" data-testid="timemachine-playlist-version">
      {version && (
        <div className="grid gap-1">
          <p className="text-sm font-medium">{versionSpan(version)}</p>
          {version.summary && <p className="text-sm text-muted-foreground">Then changed: {version.summary}</p>}
          {version.name && version.name !== head.name && <p className="text-sm text-muted-foreground">It was called “{version.name}”.</p>}
          {at && !at.certain && <p className="text-sm text-amber-700 dark:text-amber-400">This is the oldest version kept: it may have begun after that date.</p>}
        </div>
      )}
      <Notes notes={first.notes} />
      <CoverageNote warnings={first.warnings.filter((w) => w.code !== "revisions_start_1_12")} />
      {first.rules_only ? (
        <p className="text-sm text-muted-foreground">This smart playlist’s versions keep its rules, not its tracks.</p>
      ) : (
        <>
          <p className="text-sm">
            {countLabel(first.total, "entry", "entries")}
            {first.references > 0 && `, ${countLabel(first.references, "recording")} that can’t be played now`}
          </p>
          {items.length > 0 && (
            <ItemActions
              items={items}
              label={`${name}, ${label.toLowerCase()}`}
              contextId={contextId}
              playlistName={`${name} (as of ${version?.valid_until ? formatDate(version.valid_until) : formatDate(now)})`}
              save={Boolean(revisionId) && !head.smart}
              onSave={
                revisionId
                  ? async (newName) => {
                      const saved = await historicalPlaylistsApi.saveVersion(head.id, revisionId, newName);
                      return { playlist_id: saved.playlist_id, name: saved.name, added: saved.entries - saved.slots, left_out: saved.skipped + saved.hidden };
                    }
                  : undefined
              }
              saveNote="A new playlist holding exactly this version, in order with repeats. Tracks deleted since become empty slots with their names. The original playlist isn’t changed."
            />
          )}
          <ItemList items={items} label={`Entries of ${name}, ${label.toLowerCase()}`} contextId={contextId} hidden={first.hidden} evidence={false} empty={<p className="text-sm text-muted-foreground">It was empty.</p>} />
          <MoreButton hasMore={Boolean(content.hasNextPage)} loading={content.isFetchingNextPage} onLoad={() => void content.fetchNextPage()} />
        </>
      )}
      {version && <CompareWithNow version={version} head={head} />}
    </div>
  );
}

function Removed({ head }: { head: PlaylistHead }) {
  const removed = useInfiniteQuery({
    queryKey: historicalPlaylistKeys.removed(head.id),
    queryFn: ({ pageParam }) => historicalPlaylistsApi.removed(head.id, pageParam),
    initialPageParam: 0,
    getNextPageParam: (_last, pages) => nextPage(pages),
    retry: retryUnlessDisabled,
  });
  const pages = removed.data?.pages;
  const items = useMemo(() => pages?.flatMap((p) => p.items) ?? [], [pages]);
  const first = pages?.[0];
  if (removed.isPending) return <ListSkeleton rows={3} />;
  if (removed.isError) return <LoadError error={removed.error} title="Couldn’t load what was removed" onRetry={() => void removed.refetch()} />;
  if (!first) return null;
  return (
    <div className="grid min-w-0 gap-3" data-testid="timemachine-playlist-removed">
      <Notes notes={first.notes} />
      {first.steps.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-muted-foreground">Each change ({first.steps.length.toLocaleString("en-US")})</summary>
          <ul className="mt-2 grid gap-0.5">
            {first.steps.map((s) => (
              <li key={s.at}>
                <span className="tabular-nums">{formatDateTime(s.at)}</span>: {stepText(s)}
              </li>
            ))}
          </ul>
        </details>
      )}
      <ItemList
        items={items}
        label={`Removed from ${head.name}`}
        contextId={`playlist-removed:${head.id}`}
        hidden={first.hidden}
        evidence={(item) => {
          const e = item.evidence as { removed_at?: string; in_playlist_now?: boolean };
          return [e.removed_at ? `Removed by ${formatDateTime(e.removed_at)}` : null, e.in_playlist_now ? "In the playlist again now" : null].filter(Boolean).join(" · ");
        }}
        empty={<p className="text-sm text-muted-foreground">Nothing was removed in the versions Sonara keeps.</p>}
      />
      <MoreButton hasMore={Boolean(removed.hasNextPage)} loading={removed.isFetchingNextPage} onLoad={() => void removed.fetchNextPage()} />
    </div>
  );
}

export function PlaylistHistory({ playlistId }: { playlistId: string }) {
  const access = useVaultAccess();
  const [now] = useState(() => new Date().toISOString());
  const versions = useQuery({ queryKey: historicalPlaylistKeys.versions(playlistId), queryFn: () => historicalPlaylistsApi.versions(playlistId), retry: retryUnlessDisabled, enabled: access.use });
  const ordered = useMemo(() => chronological(versions.data?.versions ?? []), [versions.data]);
  const [picked, setPicked] = useState<number | null>(null);
  const [date, setDate] = useState("");
  const [mode, setMode] = useState<"version" | "date">("version");
  const [tab, setTab] = useState("versions");

  if (!access.use) return <VaultAccessNeeded permission="vault.use" what="Historical playlists" demo={access.demo} />;
  if (versions.isPending) {
    return (
      <LoadingRegion label="Loading the playlist’s versions">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  }
  if (versions.isError) {
    if (isApiError(versions.error) && versions.error.status === 404) return <EmptyState icon={ListMusic} title="Playlist not found" description="Only your own playlists have earlier versions here." />;
    return <LoadError error={versions.error} title="Couldn’t load the playlist’s versions" onRetry={() => void versions.refetch()} />;
  }
  const data = versions.data;
  const head = data.playlist;
  // default: the newest earlier version when there is one, else the playlist as it is
  const index = Math.min(picked ?? Math.max(0, ordered.length - (ordered.length > 1 ? 2 : 1)), ordered.length - 1);
  const version = ordered[index];
  const target: Target | null = mode === "date" && date ? { mode: "date", date } : version ? { mode: "version", version } : null;
  return (
    <div className="grid min-w-0 gap-5" data-testid="timemachine-playlist-history">
      <SectionHeading
        title={`Earlier versions of ${head.name}`}
        description={REVISIONS_START}
        actions={
          <>
            {!head.deleted && (
              <Button variant="outline" asChild>
                <Link href={`/playlists/${head.id}`}>
                  <ListMusic aria-hidden /> Playlist
                </Link>
              </Button>
            )}
            <Button variant="outline" asChild>
              <Link href={vaultRevisionsHref(head)} data-testid="timemachine-playlist-restore-link">
                <History aria-hidden /> Restore in Vault
              </Link>
            </Button>
          </>
        }
      />
      {head.deleted && (
        <p className="rounded-xl border bg-muted/40 p-3 text-sm">
          This playlist was deleted{head.deleted_at ? ` on ${formatDate(head.deleted_at)}` : ""}.{" "}
          {head.bin_entry_id && (
            <>
              It’s in the{" "}
              <Link href="/vault/recycle-bin" className="underline underline-offset-4">
                recycle bin
              </Link>
              {head.expires_at ? ` until ${formatDate(head.expires_at)}` : ""}.
            </>
          )}
        </p>
      )}
      <Notes notes={data.notes} />
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList aria-label="Playlist history" className="h-auto flex-wrap">
          <TabsTrigger value="versions">Versions</TabsTrigger>
          {!head.smart && <TabsTrigger value="removed">Removed over time</TabsTrigger>}
        </TabsList>
        <TabsContent value="versions" className="grid min-w-0 gap-5 pt-3">
          <div className="grid min-w-0 gap-3 rounded-xl border bg-card p-3">
            {ordered.length > 1 ? (
              <div className="grid gap-2">
                <p className="text-sm font-medium" id="tm-version-slider-label">
                  {data.count === 1 ? "1 earlier version" : `${data.count.toLocaleString("en-US")} earlier versions`}, oldest on the left
                </p>
                <Slider
                  min={0}
                  max={ordered.length - 1}
                  step={1}
                  value={[index]}
                  onValueChange={([v]) => {
                    setPicked(v);
                    setMode("version");
                  }}
                  className="py-3"
                  thumbProps={{ "aria-labelledby": "tm-version-slider-label", "aria-valuetext": version ? versionValueText(version, index, ordered.length) : undefined }}
                  data-testid="timemachine-version-slider"
                />
                <div className="flex justify-between text-xs text-muted-foreground" aria-hidden>
                  <span>{ordered[0].valid_until ? formatDate(ordered[0].valid_until) : "Oldest"}</span>
                  <span>Now</span>
                </div>
              </div>
            ) : (
              <p className="text-sm text-muted-foreground">No earlier versions are kept yet: Vault keeps one before each change.</p>
            )}
            <div className="flex flex-wrap items-end gap-2">
              <FormField label="Or as it was on" className="w-full sm:w-56">
                {(control) => <Input {...control} type="date" value={date} max={now.slice(0, 10)} onChange={(e) => setDate(e.target.value)} data-testid="timemachine-playlist-date" />}
              </FormField>
              <Button variant="outline" onClick={() => setMode("date")} disabled={!date} data-testid="timemachine-playlist-date-show">
                Show that day
              </Button>
              {mode === "date" && (
                <Button variant="ghost" onClick={() => setMode("version")}>
                  Back to the slider
                </Button>
              )}
            </div>
            {ordered.length > 1 && (
              <ol className="grid gap-1" aria-label="All versions">
                {[...ordered].reverse().map((v) => {
                  const i = ordered.indexOf(v);
                  const current = mode === "version" && i === index;
                  return (
                    <li key={versionKey(v)}>
                      <button
                        type="button"
                        aria-current={current ? "true" : undefined}
                        onClick={() => {
                          setPicked(i);
                          setMode("version");
                        }}
                        className="flex min-h-8 w-full flex-wrap items-center gap-x-2 rounded-lg px-2 py-1 text-left text-sm outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring aria-[current=true]:bg-accent"
                      >
                        <span>{versionSpan(v)}</span>
                        {v.entries !== null && <span className="text-xs text-muted-foreground">{countLabel(v.entries, "entry", "entries")}</span>}
                        {v.significant && <ToneBadge tone="neutral">Big change</ToneBadge>}
                      </button>
                    </li>
                  );
                })}
              </ol>
            )}
          </div>
          {target && <Content key={target.mode === "date" ? `date:${target.date}` : versionKey(target.version)} head={head} target={target} now={now} />}
        </TabsContent>
        {!head.smart && (
          <TabsContent value="removed" className="pt-3">
            {tab === "removed" && <Removed head={head} />}
          </TabsContent>
        )}
      </Tabs>
    </div>
  );
}
