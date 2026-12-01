"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { Check, Link2, Pause, Play, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { discoveryApi, searchApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ExternalRecording, OriginalInfo } from "@/lib/api/types";
import { formatDuration } from "@/lib/utils/format";
import { usePreview } from "./external-items";

type Choice = { track_id: string } | { recording_id: string } | { url: string };

/** The error to show for a failed choice: the field's own message when the server names one. */
function problemText(error: unknown): string {
  if (isApiError(error)) {
    const field = Object.values(error.fieldErrors)[0];
    if (field) return field;
  }
  return errorMessage(error, "Couldn’t choose that.");
}

/**
 * Choose a version's original by hand (people who review versions): a track in the library (linked at once), or a
 * recording on the enabled services, found with your own words or by a pasted link (it becomes the confirmed
 * candidate). Nothing found here is filtered by Sonara's automatic checks.
 */
export function ChooseOriginalDialog({
  trackId,
  versionTitle,
  title,
  artist,
  onChosen,
  onClose,
}: {
  trackId: string;
  versionTitle: string;
  title: string | null;
  artist: string | null;
  onChosen: (next: OriginalInfo) => void;
  onClose: () => void;
}) {
  const [tab, setTab] = useState("library");
  const [problem, setProblem] = useState<string | null>(null);
  const choose = useMutation({
    mutationFn: (choice: Choice) => discoveryApi.chooseOriginal(trackId, choice),
    onSuccess: (next) => {
      onChosen(next);
      onClose();
    },
    onError: (error) => setProblem(problemText(error)),
  });
  const pick = (choice: Choice) => {
    setProblem(null);
    choose.mutate(choice);
  };
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[88dvh] overflow-y-auto sm:max-w-xl" data-testid="choose-original-dialog">
        <DialogHeader>
          <DialogTitle>Choose the original</DialogTitle>
          <DialogDescription>
            The recording “{versionTitle}” is a version of. Your choice is confirmed in your name, and searches don’t replace it.
          </DialogDescription>
        </DialogHeader>
        {problem && (
          <p role="alert" className="text-sm text-destructive">
            {problem}
          </p>
        )}
        <Tabs value={tab} onValueChange={setTab} className="min-w-0">
          <TabsList aria-label="Where the original is" className="max-w-full">
            <TabsTrigger value="library">In your library</TabsTrigger>
            <TabsTrigger value="services">On your services</TabsTrigger>
          </TabsList>
          <TabsContent value="library" className="pt-3">
            <LibraryChoice trackId={trackId} initial={title ?? ""} busy={choose.isPending} onPick={(id) => pick({ track_id: id })} />
          </TabsContent>
          <TabsContent value="services" className="pt-3">
            <ServiceChoice
              trackId={trackId}
              initial={[artist, title].filter(Boolean).join(" ")}
              busy={choose.isPending}
              onPick={(id) => pick({ recording_id: id })}
              onLink={(url) => pick({ url })}
            />
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}

function LibraryChoice({ trackId, initial, busy, onPick }: { trackId: string; initial: string; busy: boolean; onPick: (trackId: string) => void }) {
  const [q, setQ] = useState(initial);
  const [debounced, setDebounced] = useState(initial.trim());
  useEffect(() => {
    const t = window.setTimeout(() => setDebounced(q.trim()), 300);
    return () => window.clearTimeout(t);
  }, [q]);
  const results = useQuery({
    queryKey: ["search", "choose-original", debounced],
    queryFn: ({ signal }) => searchApi.search(debounced, 10, signal),
    enabled: debounced.length >= 2,
  });
  const tracks = (results.data?.tracks ?? []).filter((t) => t.id !== trackId);
  return (
    <div className="grid gap-3">
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input value={q} onChange={(e) => setQ(e.target.value)} className="pl-9" aria-label="Search your library" placeholder="Search your library" />
      </div>
      {debounced.length >= 2 && !results.isPending && tracks.length === 0 && <p className="text-sm text-muted-foreground">No tracks in your library match.</p>}
      <ul className="grid gap-1" aria-label="Tracks in your library">
        {tracks.map((t) => (
          <li key={t.id} className="flex min-w-0 items-center gap-3 rounded-lg p-2 hover:bg-muted/40">
            <div className="grid min-w-0 flex-1 gap-0.5">
              <p className="truncate text-sm font-medium">{t.title}</p>
              <p className="truncate text-xs text-muted-foreground">
                {[t.artists.map((a) => a.name).join(", "), t.album?.title, t.duration_ms ? formatDuration(t.duration_ms / 1000) : null].filter(Boolean).join(" · ")}
              </p>
            </div>
            <Button size="sm" variant="outline" disabled={busy} onClick={() => onPick(t.id)} aria-label={`This is the original: ${t.title} by ${t.artists.map((a) => a.name).join(", ")}`}>
              <Check aria-hidden /> This is the original
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ServiceChoice({
  trackId,
  initial,
  busy,
  onPick,
  onLink,
}: {
  trackId: string;
  initial: string;
  busy: boolean;
  onPick: (recordingId: string) => void;
  onLink: (url: string) => void;
}) {
  const [q, setQ] = useState(initial);
  const [url, setUrl] = useState("");
  const preview = usePreview();
  const lookup = useMutation({ mutationFn: (words: string) => discoveryApi.lookupOriginal(trackId, words) });
  const items: ExternalRecording[] = lookup.data?.items ?? [];
  return (
    <div className="grid gap-3">
      <form
        className="flex flex-wrap gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (q.trim()) lookup.mutate(q.trim());
        }}
      >
        <Input value={q} onChange={(e) => setQ(e.target.value)} className="min-w-0 flex-1 basis-56" aria-label="Search your services" placeholder="Artist and title" maxLength={200} />
        <Button type="submit" variant="outline" disabled={!q.trim() || lookup.isPending}>
          <Search aria-hidden /> {lookup.isPending ? "Searching…" : "Search"}
        </Button>
      </form>
      {lookup.isError && (
        <p role="alert" className="text-sm text-destructive">
          {errorMessage(lookup.error, "Couldn’t search the services.")}
        </p>
      )}
      {lookup.isSuccess && items.length === 0 && <p className="text-sm text-muted-foreground">Your services found nothing for those words.</p>}
      {items.length > 0 && (
        <ul className="grid gap-2" aria-label="Recordings on your services">
          {items.map((r) => (
            <li key={r.id} className="flex min-w-0 flex-wrap items-center gap-3 rounded-lg bg-muted/40 p-2" data-testid="original-lookup-result">
              <Artwork src={r.artwork_url} alt="" className="size-12" rounded="rounded-md" sizes="48px" />
              <div className="grid min-w-0 flex-1 basis-40 gap-0.5">
                <p className="truncate text-sm font-medium">{r.title}</p>
                <p className="truncate text-xs text-muted-foreground">
                  {[r.artists.join(", "), r.album, r.release_year, r.duration_ms ? formatDuration(r.duration_ms / 1000) : null].filter(Boolean).join(" · ")}
                </p>
                {r.links.length > 0 && <p className="truncate text-xs text-muted-foreground">{r.links.map((l) => l.name).join(", ")}</p>}
              </div>
              <div className="flex flex-wrap gap-1">
                {r.preview_url && (
                  <Button size="sm" variant="ghost" aria-pressed={preview.playing === r.id} onClick={() => preview.toggle(r.id, r.preview_url!)} aria-label={`Preview ${r.title}`}>
                    {preview.playing === r.id ? <Pause aria-hidden /> : <Play aria-hidden />} Preview
                  </Button>
                )}
                <Button size="sm" variant="outline" disabled={busy} onClick={() => onPick(r.id)} aria-label={`This is the original: ${r.title} by ${r.artists.join(", ")}`}>
                  <Check aria-hidden /> This is the original
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}
      <form
        className="grid gap-2 rounded-xl border bg-background/40 p-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (url.trim()) onLink(url.trim());
        }}
      >
        <label htmlFor="original-link" className="text-sm font-medium">
          Or paste a link to the track
        </label>
        <p className="text-xs text-muted-foreground">A track page on one of your enabled services that can look tracks up, such as Deezer, Apple Music, TIDAL or SoundCloud.</p>
        <div className="flex flex-wrap gap-2">
          <Input id="original-link" type="url" inputMode="url" value={url} onChange={(e) => setUrl(e.target.value)} className="min-w-0 flex-1 basis-56" placeholder="https://" maxLength={500} />
          <Button type="submit" variant="outline" disabled={!url.trim() || busy}>
            <Link2 aria-hidden /> Use this link
          </Button>
        </div>
      </form>
    </div>
  );
}
