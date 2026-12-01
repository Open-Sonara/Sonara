"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, Mic2, Minus, PencilLine, Plus, RefreshCw, RotateCcw } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { DemoReason } from "@/components/demo/demo-reason";
import { ChangeLyricsButton, LyricsPreviewBar, useLyricsPreview } from "@/components/lyrics/lyrics-change";
import { LyricsSharing } from "@/components/lyrics/lyrics-sharing";
import { LyricsSyncEditor } from "@/components/lyrics/lyrics-sync-editor";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Lyrics } from "@/lib/api/types";
import { LYRICS_SOURCE_LABELS, OFFSET_STEP_MS, activeLineIndex, looksLikeLrc, lyricsView, nudgeOffset, offsetLabel, seekTimeForLine } from "@/lib/player/lyrics";
import { cn } from "@/lib/utils";
import { sendRemoteCommand, useDisplayedTrack, useRemoteDevice, useRemotePosition, useRemoteState } from "@/components/connect/use-remote";
import { useLyricsPrefsStore } from "@/stores/lyrics-prefs-store";
import { usePlayerStore } from "@/stores/player-store";
import { LyricLineText, useLyricsClock } from "./lyric-line-text";
import { useDeviceWords } from "@/lib/desktop/use-device-words";

function LyricsEditor({ trackId, lyrics, open, onOpenChange }: { trackId: string; lyrics: Lyrics; open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const [text, setText] = useState(lyrics.lrc ?? lyrics.plain ?? "");
  const [instrumental, setInstrumental] = useState(lyrics.status === "instrumental");
  const [language, setLanguage] = useState(lyrics.language ?? "");
  const [error, setError] = useState<string | null>(null);
  const synced = looksLikeLrc(text);
  const save = useMutation({
    mutationFn: () =>
      tracksApi.saveLyrics(
        trackId,
        instrumental
          ? { instrumental: true, language: language.trim() || null }
          : synced
            ? { lrc: text, language: language.trim() || null }
            : { plain: text, language: language.trim() || null },
      ),
    onSuccess: (saved) => {
      queryClient.setQueryData(queryKeys.lyrics(trackId), saved);
      toast.success("Lyrics saved");
      onOpenChange(false);
    },
    onError: (err) => {
      if (isApiError(err) && Object.keys(err.fields).length) setError(Object.values(err.fieldErrors).join(" "));
      else setError(errorMessage(err, "Couldn’t save the lyrics."));
    },
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-xl" data-testid="lyrics-editor">
        <DialogHeader>
          <DialogTitle>Edit lyrics</DialogTitle>
          <DialogDescription>Paste LRC (with [mm:ss.xx] timestamps) for synced lyrics, or plain text. Your edit is kept over file tags and LRCLIB.</DialogDescription>
        </DialogHeader>
        <FormAlert>{error}</FormAlert>
        <SwitchRow
          className="py-0"
          title="Instrumental"
          description="Mark the track as having no lyrics."
          control={(p) => <Switch {...p} checked={instrumental} onCheckedChange={setInstrumental} />}
        />
        {!instrumental && (
          <FormField label="Lyrics" hint={text.trim() ? (synced ? "Recognised as synced LRC." : "Saved as plain text.") : undefined}>
            {(control) => (
              <Textarea {...control} value={text} onChange={(e) => setText(e.target.value)} className="min-h-64 font-mono text-sm" spellCheck={false} maxLength={100_000} />
            )}
          </FormField>
        )}
        <FormField label="Language" optional hint="A code such as en or ja.">
          {(control) => <Input {...control} value={language} onChange={(e) => setLanguage(e.target.value)} className="max-w-32 font-mono" maxLength={16} />}
        </FormField>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="button" onClick={() => save.mutate()} disabled={save.isPending || (!instrumental && !text.trim())}>
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function SyncedLines({ lyrics, large }: { lyrics: Lyrics; large: boolean }) {
  const localTime = usePlayerStore((s) => s.currentTime);
  const localPlaying = usePlayerStore((s) => s.isPlaying);
  const localSeek = usePlayerStore((s) => s.seek);
  const remote = useRemoteDevice();
  const remotePosition = useRemotePosition();
  const remoteState = useRemoteState();
  const currentTime = remote ? remotePosition : localTime;
  const playing = remote ? Boolean(remoteState?.playing) : localPlaying;
  const seek = remote ? (seconds: number) => sendRemoteCommand("seek", Math.max(0, Math.round(seconds * 1000))) : localSeek;
  const prefs = useLyricsPrefsStore((s) => s.prefs);
  const containerRef = useRef<HTMLOListElement>(null);
  const userScrollUntil = useRef(0);
  const active = activeLineIndex(lyrics.lines, currentTime * 1000, lyrics.offset_ms);
  useLyricsClock(containerRef, currentTime, playing, lyrics.offset_ms, prefs.word_highlight && (lyrics.word_synced || prefs.estimate_words));

  useEffect(() => {
    if (active < 0 || Date.now() < userScrollUntil.current) return;
    const el = containerRef.current?.querySelector<HTMLElement>(`[data-line="${active}"]`);
    el?.scrollIntoView({ block: "center", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }, [active]);

  const pauseAutoScroll = () => {
    userScrollUntil.current = Date.now() + 4000;
  };

  return (
    <ol ref={containerRef} className="grid gap-1 py-2" aria-label="Synced lyrics" onWheel={pauseAutoScroll} onTouchMove={pauseAutoScroll} onKeyDown={pauseAutoScroll} data-testid="synced-lyrics">
      {lyrics.lines.map((line, i) => (
        <li key={`${line.time_ms}-${i}`}>
          <button
            type="button"
            data-line={i}
            aria-current={i === active ? "true" : undefined}
            onClick={() => seek(seekTimeForLine(line, lyrics.offset_ms))}
            className={cn(
              "w-full rounded-lg px-2 py-1 text-left font-semibold tracking-tight outline-none transition-colors duration-200 focus-visible:ring-2 focus-visible:ring-ring",
              large ? "text-2xl md:text-3xl" : "text-lg",
              i === active ? "text-foreground" : i < active ? "text-muted-foreground/70 hover:text-foreground" : "text-muted-foreground hover:text-foreground",
            )}
          >
            <LyricLineText line={line} nextMs={lyrics.lines[i + 1]?.time_ms ?? null} active={i === active} prefs={prefs} />
          </button>
        </li>
      ))}
    </ol>
  );
}

/** Lyrics for the current track: synced (highlighted, click to seek) or plain, with honest empty states. */
export function LyricsPanel({ large = false }: { large?: boolean }) {
  const { track: shown, remote: remoteDevice } = useDisplayedTrack();
  const words = useDeviceWords();
  const queryClient = useQueryClient();
  const canEdit = useCanEditMetadata();
  const trackId = shown?.id ?? "";
  const previewing = useLyricsPreview(trackId);
  const lyrics = useQuery({ queryKey: queryKeys.lyrics(trackId), queryFn: () => tracksApi.lyrics(trackId), enabled: Boolean(trackId) });
  const [editing, setEditing] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [resetting, setResetting] = useState(false);
  const tried = useRef<string | null>(null);
  const apply = (data: Lyrics) => queryClient.setQueryData(queryKeys.lyrics(data.track_id), data);
  const fetchNow = useMutation({
    mutationFn: ({ id, force }: { id: string; force: boolean }) => tracksApi.fetchLyrics(id, force),
    onSuccess: apply,
    onError: (error, { force }) => {
      void lyrics.refetch();
      if (force) toast.error(isApiError(error) && error.status === 503 ? "Online lookups (LRCLIB) are turned off." : errorMessage(error, "Couldn’t look the lyrics up."));
    },
  });
  const offset = useMutation({
    mutationFn: (ms: number) => tracksApi.lyricsOffset(trackId, ms),
    onMutate: (ms) => {
      const previous = queryClient.getQueryData<Lyrics>(queryKeys.lyrics(trackId));
      if (previous) apply({ ...previous, offset_ms: ms });
      return { previous };
    },
    onSuccess: apply,
    onError: (error, _ms, ctx) => {
      if (ctx?.previous) apply(ctx.previous);
      toast.error(errorMessage(error, "Couldn’t save the offset."));
    },
  });

  // Look the track up once when a lookup is due (demo guests can't: lookups change what everyone sees).
  const { mutate: fetchMutate } = fetchNow;
  const fetchDemo = useDemoRestriction("shared_changes");
  useEffect(() => {
    if (fetchDemo) return;
    if (lyrics.data?.lookup === "available" && tried.current !== trackId) {
      tried.current = trackId;
      fetchMutate({ id: trackId, force: false });
    }
  }, [lyrics.data?.lookup, trackId, fetchMutate, fetchDemo]);

  if (!shown) return <EmptyState icon={Mic2} title="Nothing playing" description="Lyrics for the current track show here." />;
  if (previewing) {
    // Phase 32a: another candidate, following the song before it's confirmed (the stored lyrics are untouched).
    const candidate = previewing.lyrics;
    return (
      <div className="grid min-w-0 gap-3" data-testid="lyrics-panel" data-view="preview">
        <LyricsPreviewBar preview={previewing.preview} />
        {candidate.synced && candidate.lines.length > 0 ? (
          <SyncedLines key={previewing.preview.candidate.id} lyrics={candidate} large={large} />
        ) : candidate.plain ? (
          <p className={cn("whitespace-pre-line py-2 leading-relaxed", large ? "text-lg" : "text-sm")} data-testid="plain-lyrics">
            {candidate.plain}
          </p>
        ) : (
          <EmptyState icon={Mic2} title="Instrumental" description="These say the track has no lyrics." />
        )}
      </div>
    );
  }
  if (lyrics.isPending) return <Skeleton className="h-48" />;
  if (lyrics.isError) return <EmptyState icon={Mic2} title="Couldn’t load lyrics" description={errorMessage(lyrics.error)} />;
  const data = lyrics.data;
  const view = lyricsView(data, fetchNow.isPending && !fetchNow.variables?.force);

  return (
    <div className="grid min-w-0 gap-3" data-testid="lyrics-panel" data-view={view}>
      {view === "looking" ? (
        <p className="py-8 text-center text-sm text-muted-foreground" aria-live="polite">
          Looking for lyrics…
        </p>
      ) : view === "synced" ? (
        <SyncedLines lyrics={data} large={large} />
      ) : view === "plain" ? (
        <p className={cn("whitespace-pre-line py-2 leading-relaxed", large ? "text-lg" : "text-sm")} data-testid="plain-lyrics">
          {data.plain}
        </p>
      ) : view === "instrumental" ? (
        <EmptyState icon={Mic2} title="Instrumental" description="This track has no lyrics." />
      ) : view === "error" ? (
        <EmptyState icon={Mic2} title="Couldn’t look lyrics up" description={`${data.error ? `${data.error}. ` : ""}Sonara tries again later.`} />
      ) : view === "disabled" ? (
        <EmptyState
          icon={Mic2}
          title="No lyrics stored"
          description={canEdit ? "Online lookups (LRCLIB) are turned off in Settings → Lyrics. You can add lyrics by hand." : "Online lookups are turned off on this server."}
          action={
            canEdit ? (
              <Button asChild variant="outline" size="sm">
                <Link href="/settings/lyrics">Lyrics settings</Link>
              </Button>
            ) : undefined
          }
        />
      ) : (
        <EmptyState
          icon={Mic2}
          title="No lyrics for this track"
          description={
            fetchDemo && data.lookup === "available"
              ? "Nothing in the file’s tags. Looking them up online:"
              : data.next_retry_at && data.lookup === "later"
                ? "Nothing was found. Sonara looks again later."
                : "Nothing in the file’s tags or online."
          }
          action={fetchDemo && data.lookup === "available" ? <DemoReason /> : undefined}
        />
      )}

      {(view === "synced" || view === "plain") && data.source && (
        <p className="text-xs text-muted-foreground">
          {data.source === "lrcred" && data.source_url ? (
            <>
              From{" "}
              <a href={data.source_url} target="_blank" rel="noreferrer noopener" className="underline underline-offset-2" data-testid="lyrics-lrcred-credit">
                lrc.red
              </a>
            </>
          ) : (
            (LYRICS_SOURCE_LABELS[data.source] ?? data.source)
          )}
          {data.locked && data.source !== "user" ? " · Chosen" : ""}
          {view === "synced" && data.word_synced ? " · Word by word" : ""}
          {data.language ? ` · ${data.language}` : ""}
        </p>
      )}

      {canEdit && view !== "looking" && (
        <div className="flex flex-wrap items-center gap-1.5 border-t pt-3" aria-label="Lyrics tools" role="group">
          {view === "synced" && (
            <span className="flex items-center gap-1" data-testid="lyrics-offset">
              <Button size="icon-sm" variant="outline" aria-label="Show lines 0.1 s earlier" onClick={() => offset.mutate(nudgeOffset(data.offset_ms, -OFFSET_STEP_MS))}>
                <Minus aria-hidden />
              </Button>
              <span className="min-w-28 text-center text-xs tabular-nums text-muted-foreground" aria-live="polite">
                {offsetLabel(data.offset_ms)}
              </span>
              <Button size="icon-sm" variant="outline" aria-label="Show lines 0.1 s later" onClick={() => offset.mutate(nudgeOffset(data.offset_ms, OFFSET_STEP_MS))}>
                <Plus aria-hidden />
              </Button>
            </span>
          )}
          <ChangeLyricsButton
            target={{ trackId, title: `${shown.title} · ${shown.artists.map((a) => a.name).join(", ")}` }}
            hasLyrics={view === "synced" || view === "plain" || view === "instrumental"}
          />
          <Button size="sm" variant="ghost" onClick={() => setEditing(true)}>
            <PencilLine aria-hidden /> {view === "synced" || view === "plain" ? "Edit" : "Add lyrics"}
          </Button>
          {(view === "synced" || view === "plain") && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setSyncing(true)}
              disabled={Boolean(remoteDevice)}
              title={remoteDevice ? `Play the song ${words.on} to sync it` : undefined}
              data-testid="lyrics-sync-open"
            >
              <AudioLines aria-hidden /> {data.word_synced ? "Sync again" : "Sync word by word"}
            </Button>
          )}
          {!data.locked && data.lookup !== "disabled" && (
            <Button size="sm" variant="ghost" onClick={() => fetchNow.mutate({ id: trackId, force: true })} disabled={fetchNow.isPending}>
              <RefreshCw aria-hidden /> {fetchNow.isPending ? "Looking…" : "Look up again"}
            </Button>
          )}
          {data.status !== "unknown" && (
            <Button size="sm" variant="ghost" onClick={() => setResetting(true)}>
              <RotateCcw aria-hidden /> Reset to file
            </Button>
          )}
        </div>
      )}
      {view !== "looking" && <LyricsSharing key={`share-${trackId}`} trackId={trackId} lyrics={data} />}
      {canEdit && editing && <LyricsEditor key={trackId} trackId={trackId} lyrics={data} open onOpenChange={setEditing} />}
      {canEdit && syncing && shown && (
        <LyricsSyncEditor key={trackId} trackId={trackId} trackTitle={`${shown.title} · ${shown.artists.map((a) => a.name).join(", ")}`} lyrics={data} open onOpenChange={setSyncing} />
      )}
      <ConfirmDialog
        open={resetting}
        onOpenChange={setResetting}
        title="Reset lyrics to the file?"
        description="Stored lyrics (including your edit) are forgotten and read again from the file’s tags or an .lrc file. LRCLIB fills the gap later if it’s turned on."
        confirmLabel="Reset"
        onConfirm={async () => {
          try {
            apply(await tracksApi.resetLyrics(trackId));
            toast.success("Lyrics reset to the file");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t reset the lyrics."));
            throw error;
          }
        }}
      />
    </div>
  );
}
