"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Ban, Combine, ExternalLink, FileAudio, Merge, Pause, Play, Plus, RotateCcw, Scissors, Search, Trash2, Wand2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { compilationsApi, searchApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { CompilationDetectMethod, CompilationImport, CompilationResult, TracklistTimes } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import {
  addMarkerAt,
  bareLengths,
  CHAPTER_STATUS_LABELS,
  chapterFieldErrors,
  chapterProblems,
  formatTime,
  mergeWithNext,
  ORIGIN_LABELS,
  originalOutcome,
  parseTime,
  setTime,
  splitAt,
  STATUS_LABELS,
  toDrafts,
  toPayload,
  type DraftChapter,
} from "@/lib/compilations/compilations";
import { streamUrlWith } from "@/lib/player/sound";
import { cn } from "@/lib/utils";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { usePlayerStore } from "@/stores/player-store";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { ProcessDialog, useWritableRoots } from "./process-dialog";
import { PlacementReport, ReviewNotice } from "./split-notices";
import { Timeline } from "./timeline";
import { IMPORTER_OFF, useCompilationOptions } from "./use-compilation-options";

export const compilationKey = (id: string) => ["compilations", id] as const;

function statusTone(status: string) {
  return status === "completed" || status === "done" ? "good" : status === "failed" ? "bad" : status === "processing" || status === "duplicate" || status === "pending" ? "warning" : "neutral";
}

/** A time field that accepts m:ss, h:mm:ss and fractions; it commits on blur or Enter. */
function TimeInput({ value, onCommit, label, disabled, error }: { value: number; onCommit: (ms: number) => void; label: string; disabled?: boolean; error?: string }) {
  const [text, setText] = useState(formatTime(value));
  const [last, setLast] = useState(value);
  const [bad, setBad] = useState(false);
  if (value !== last) {
    setLast(value);
    setText(formatTime(value));
    setBad(false);
  }
  const commit = () => {
    const ms = parseTime(text);
    if (ms === null) return setBad(true);
    setBad(false);
    if (ms !== value) onCommit(ms);
    else setText(formatTime(value));
  };
  return (
    <span className="grid gap-0.5">
      <Input
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            commit();
          }
        }}
        aria-label={label}
        aria-invalid={bad || Boolean(error) || undefined}
        disabled={disabled}
        inputMode="decimal"
        className="h-8 w-24 font-mono text-xs tabular-nums"
      />
      {(bad || error) && <span className="text-[0.7rem] text-destructive">{bad ? "Use m:ss or h:mm:ss" : error}</span>}
    </span>
  );
}

function Messages({ warnings, errors }: { warnings: string[]; errors: string[] }) {
  if (warnings.length === 0 && errors.length === 0) return null;
  return (
    <div className="grid gap-2" data-testid="chapter-messages">
      {errors.length > 0 && (
        <ul role="alert" className="grid gap-1 rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-sm">
          {errors.map((e) => (
            <li key={e} className="flex items-start gap-2">
              <Ban className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden /> {e}
            </li>
          ))}
        </ul>
      )}
      {warnings.length > 0 && (
        <ul role="status" className="grid gap-1 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm">
          {warnings.map((w) => (
            <li key={w} className="flex items-start gap-2">
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden /> {w}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function DetailsForm({ imp, editable }: { imp: CompilationImport; editable: boolean }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState({ name: imp.name, album: imp.album ?? "", album_artist: imp.album_artist ?? "", same_artist: imp.same_artist });
  const save = useMutation({
    mutationFn: () =>
      compilationsApi.update(imp.id, { name: form.name.trim(), album: form.album.trim() || null, album_artist: form.album_artist.trim() || null, same_artist: form.same_artist && Boolean(form.album_artist.trim()) }),
    onSuccess: (saved) => {
      queryClient.setQueryData(compilationKey(imp.id), saved);
      toast.success("Details saved.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the details.")),
  });
  const dirty = form.name !== imp.name || form.album !== (imp.album ?? "") || form.album_artist !== (imp.album_artist ?? "") || form.same_artist !== imp.same_artist;
  return (
    <form
      className="grid gap-3 sm:grid-cols-[1fr_1fr_1fr_auto] sm:items-end"
      onSubmit={(e) => {
        e.preventDefault();
        if (form.name.trim()) save.mutate();
      }}
      data-testid="compilation-details"
    >
      <FormField label="Name">{(c) => <Input {...c} value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} maxLength={300} disabled={!editable} />}</FormField>
      <FormField label="Album" optional hint="Used for every track unless a chapter has its own.">
        {(c) => <Input {...c} value={form.album} onChange={(e) => setForm((f) => ({ ...f, album: e.target.value }))} maxLength={500} disabled={!editable} />}
      </FormField>
      <FormField label="Album artist" optional>
        {(c) => <Input {...c} value={form.album_artist} onChange={(e) => setForm((f) => ({ ...f, album_artist: e.target.value }))} maxLength={500} disabled={!editable} />}
      </FormField>
      <Button type="submit" variant="outline" disabled={!editable || !dirty || !form.name.trim() || save.isPending}>
        Save details
      </Button>
      <div className="flex items-start gap-2 sm:col-span-4">
        <Checkbox
          id="same-artist"
          checked={form.same_artist}
          onCheckedChange={(v) => setForm((f) => ({ ...f, same_artist: v === true }))}
          disabled={!editable || !form.album_artist.trim()}
          className="mt-0.5"
          aria-describedby="same-artist-hint"
        />
        <span className="grid gap-0.5">
          <Label htmlFor="same-artist" className="font-normal">
            Every song is by the album artist
          </Label>
          <span id="same-artist-hint" className="text-xs text-muted-foreground">
            For an album or concert by one artist. Otherwise songs without an artist of their own become “Unknown Artist” and are identified by recognition when they’re split into files.
          </span>
        </span>
      </div>
    </form>
  );
}

function PasteTracklist({ imp, onResult, disabled }: { imp: CompilationImport; onResult: (r: CompilationResult) => void; disabled: boolean }) {
  const [text, setText] = useState("");
  const [format, setFormat] = useState<"auto" | "timestamps" | "cue" | "json">("auto");
  const [times, setTimes] = useState<TracklistTimes>("auto");
  const parse = useMutation({
    mutationFn: () => compilationsApi.parse(imp.id, text, format, times),
    onSuccess: (r) => {
      onResult(r);
      if (r.errors.length === 0) setText("");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t read that tracklist.")),
  });
  return (
    <form
      className="grid gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (text.trim()) parse.mutate();
      }}
      data-testid="paste-tracklist"
    >
      <div className="grid gap-1.5">
        <Label htmlFor="tracklist-text">Tracklist, CUE sheet or JSON chapters</Label>
        <Textarea id="tracklist-text" value={text} onChange={(e) => setText(e.target.value)} rows={6} spellCheck={false} className="font-mono text-xs" placeholder={"00:00 Artist - Title\n03:42 Next song\n1:02:35 Another"} disabled={disabled} />
      </div>
      <div className="flex flex-wrap items-end gap-2">
        <FormField label="Format" className="w-48">
          {(c) => (
            <SelectField
              {...c}
              value={format}
              onValueChange={(v) => setFormat(v as typeof format)}
              options={[
                { value: "auto", label: "Work it out" },
                { value: "timestamps", label: "Timestamps" },
                { value: "cue", label: "CUE sheet" },
                { value: "json", label: "JSON chapters" },
              ]}
            />
          )}
        </FormField>
        {(format === "auto" || format === "timestamps") && (
          <FormField label="The times are" className="w-48">
            {(c) => (
              <SelectField
                {...c}
                value={times}
                onValueChange={(v) => setTimes(v as TracklistTimes)}
                options={[
                  { value: "auto", label: "Work it out" },
                  { value: "starts", label: "Start times" },
                  { value: "lengths", label: "Track lengths" },
                ]}
              />
            )}
          </FormField>
        )}
        <Button type="submit" variant="outline" disabled={disabled || !text.trim() || parse.isPending}>
          {parse.isPending ? "Reading…" : "Use this tracklist"}
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        Replaces the chapters below. Lines like “00:00 - Song”, “0:00 Artist - Title” or ranges such as “00:00 - 03:42 Song” work. Album tracklists with lengths (“1. Song 3:42”) are read as lengths when the times don’t increase or add up to the recording’s length; choose explicitly when they’re not.
      </p>
    </form>
  );
}

function DetectBoundaries({ imp, onResult, disabled, ffmpeg }: { imp: CompilationImport; onResult: (r: CompilationResult) => void; disabled: boolean; ffmpeg: boolean | undefined }) {
  const [method, setMethod] = useState<CompilationDetectMethod>("silence");
  const [noise, setNoise] = useState("-40");
  const [minSilence, setMinSilence] = useState("1500");
  const [minLength, setMinLength] = useState("60");
  const [albumQuery, setAlbumQuery] = useState("");
  const [lengths, setLengths] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const albums = useQuery({ queryKey: ["search", "albums", albumQuery], queryFn: ({ signal }) => searchApi.search(albumQuery, 8, signal), enabled: method === "album" && albumQuery.trim().length >= 2 });
  const detect = useMutation({
    mutationFn: (body: Parameters<typeof compilationsApi.detect>[1]) => compilationsApi.detect(imp.id, body),
    onSuccess: (r) => {
      setProblem(null);
      onResult(r);
    },
    onError: (e) => {
      if (isApiError(e) && e.status === 503) setProblem(e.message || "FFmpeg isn’t installed on the server, so the sound can’t be analysed. Paste a tracklist or use track lengths instead.");
      else if (isApiError(e) && Object.keys(e.fields).length) setProblem(Object.values(e.fields)[0]?.[0] ?? errorMessage(e, "Couldn’t detect boundaries."));
      else setProblem(errorMessage(e, "Couldn’t detect boundaries."));
    },
  });
  const runSilence = (e: FormEvent) => {
    e.preventDefault();
    const n = Number(noise);
    const m = Number(minSilence);
    if (!Number.isFinite(n) || n < -90 || n > -10) return setProblem("Noise: from -90 to -10 dB.");
    if (!Number.isInteger(m) || m < 200 || m > 30_000) return setProblem("Minimum silence: from 200 to 30000 ms.");
    detect.mutate({ method: "silence", noise_db: n, min_silence_ms: m });
  };
  const lengthsAsList = useMutation({
    mutationFn: () => compilationsApi.parse(imp.id, lengths, "timestamps", "lengths"),
    onSuccess: (r) => {
      setProblem(null);
      onResult(r);
    },
    onError: (e) => setProblem(isApiError(e) && Object.keys(e.fields).length ? (Object.values(e.fields)[0]?.[0] ?? errorMessage(e)) : errorMessage(e, "Couldn’t read those lengths.")),
  });
  const runLengths = (e: FormEvent) => {
    e.preventDefault();
    if (!lengths.trim()) return setProblem("One length per line, like 3:42 or “1. Song 3:42”.");
    const bare = bareLengths(lengths);
    // Bare lengths are durations; lines with titles ("1. Song 3:42") are an album tracklist read as lengths.
    if (bare) detect.mutate({ method: "durations", durations_ms: bare });
    else lengthsAsList.mutate();
  };
  const runTransitions = (e: FormEvent) => {
    e.preventDefault();
    const m = Number(minLength);
    if (!Number.isInteger(m) || m < 10 || m > 1800) return setProblem("Shortest song: from 10 to 1800 seconds.");
    detect.mutate({ method: "transitions", min_length_s: m });
  };
  const needsFfmpeg = ffmpeg === false && (method === "silence" || method === "transitions");
  return (
    <div className="grid gap-3" data-testid="detect-boundaries">
      <RadioGroup value={method} onValueChange={(v) => setMethod(v as typeof method)} className="flex flex-wrap gap-4" aria-label="How to find the boundaries">
        {(
          [
            ["silence", "Silences"],
            ["transitions", "Changes in the sound"],
            ["album", "An album’s track lengths"],
            ["durations", "Lengths I paste"],
          ] as const
        ).map(([value, label]) => (
          <div key={value} className="flex items-center gap-2">
            <RadioGroupItem id={`detect-${value}`} value={value} disabled={disabled} />
            <Label htmlFor={`detect-${value}`} className="font-normal">
              {label}
            </Label>
          </div>
        ))}
      </RadioGroup>
      {needsFfmpeg && (
        <p className="text-sm text-muted-foreground" data-testid="detect-needs-ffmpeg">
          Not available: FFmpeg isn’t installed on the server, so the sound can’t be analysed. Paste a tracklist or use track lengths instead.
        </p>
      )}
      {method === "transitions" && !needsFfmpeg && (
        <form className="flex flex-wrap items-end gap-2" onSubmit={runTransitions}>
          <FormField label="Shortest song (s)" hint="Boundaries are at least this far apart." className="w-44">
            {(c) => <Input {...c} value={minLength} onChange={(e) => setMinLength(e.target.value)} inputMode="numeric" disabled={disabled} />}
          </FormField>
          <Button type="submit" variant="outline" disabled={disabled || detect.isPending}>
            <Wand2 aria-hidden /> {detect.isPending ? "Listening…" : "Find transitions"}
          </Button>
          <p className="basis-full text-xs text-muted-foreground">
            Analyses the sound on the server: where its character changes or it gets quiet. Every boundary is a guess and marked uncertain. In a continuous DJ mix songs blend into each other, so a cut always includes some of the neighbouring songs.
          </p>
        </form>
      )}
      {method === "silence" && !needsFfmpeg && (
        <form className="flex flex-wrap items-end gap-2" onSubmit={runSilence}>
          <FormField label="Noise level (dB)" hint="Quieter than this counts as silence." className="w-44">
            {(c) => <Input {...c} value={noise} onChange={(e) => setNoise(e.target.value)} inputMode="numeric" disabled={disabled} />}
          </FormField>
          <FormField label="Minimum silence (ms)" hint="Shorter pauses are ignored." className="w-44">
            {(c) => <Input {...c} value={minSilence} onChange={(e) => setMinSilence(e.target.value)} inputMode="numeric" disabled={disabled} />}
          </FormField>
          <Button type="submit" variant="outline" disabled={disabled || detect.isPending}>
            <Wand2 aria-hidden /> {detect.isPending ? "Listening…" : "Find silences"}
          </Button>
          <p className="basis-full text-xs text-muted-foreground">Boundaries found this way are marked uncertain; continuous mixes rarely have clean gaps.</p>
        </form>
      )}
      {method === "album" && (
        <div className="grid gap-2">
          <div className="relative max-w-sm">
            <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input value={albumQuery} onChange={(e) => setAlbumQuery(e.target.value)} className="pl-9" aria-label="Search albums" placeholder="Search albums" disabled={disabled} />
          </div>
          <ul className="grid gap-1">
            {(albums.data?.albums ?? []).map((a) => (
              <li key={a.id}>
                <Button variant="ghost" className="h-auto w-full justify-start py-1.5 text-left" disabled={disabled || detect.isPending} onClick={() => detect.mutate({ method: "album", album_id: a.id })}>
                  {a.title}
                  {a.artist ? <span className="text-muted-foreground"> — {a.artist.name}</span> : null}
                </Button>
              </li>
            ))}
          </ul>
          <p className="text-xs text-muted-foreground">For an album played back to back: its track lengths, titles and artists become the chapters.</p>
        </div>
      )}
      {method === "durations" && (
        <form className="grid gap-2" onSubmit={runLengths}>
          <div className="grid gap-1.5">
            <Label htmlFor="detect-lengths">Track lengths, one per line</Label>
            <Textarea id="detect-lengths" value={lengths} onChange={(e) => setLengths(e.target.value)} rows={4} className="font-mono text-xs" placeholder={"3:42\n1. Second song 4:05\nArtist - Third song 2:58"} disabled={disabled} />
          </div>
          <div>
            <Button type="submit" variant="outline" disabled={disabled || detect.isPending || lengthsAsList.isPending || !lengths.trim()}>
              Use these lengths
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">Bare lengths or an album tracklist with lengths. Each track starts where the previous one ends; the boundaries are marked uncertain.</p>
        </form>
      )}
      {problem && (
        <p role="alert" className="text-sm text-destructive" data-testid="detect-problem">
          {problem}
        </p>
      )}
    </div>
  );
}

function MaterializeDialog({ imp, onClose }: { imp: CompilationImport; onClose: () => void }) {
  const router = useRouter();
  const roots = useWritableRoots(true);
  const [rootId, setRootId] = useState("");
  const go = useMutation({
    mutationFn: () => compilationsApi.materialize(imp.id, rootId || null),
    onSuccess: (made) => {
      toast.success("Turning the parts into files. Follow it on the new import.");
      onClose();
      router.push(`/compilations/${made.id}`);
    },
    onError: (e) => toast.error(isApiError(e) && e.status === 503 ? e.message || "This needs FFmpeg on the server." : errorMessage(e, "Couldn’t start that.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="materialize-dialog">
        <DialogHeader>
          <DialogTitle>Turn into files</DialogTitle>
          <DialogDescription>Cuts each part into its own file in a library (a new split import with the same chapters). Each part made into a file replaces its virtual track, so playlists, likes and history move to the file. Needs FFmpeg.</DialogDescription>
        </DialogHeader>
        <FormField label="Library for the files">
          {(c) => <SelectField {...c} value={rootId} placeholder="The default download library" onValueChange={setRootId} options={roots.writable.map((r) => ({ value: r.id, label: r.name }))} />}
        </FormField>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => go.mutate()} disabled={go.isPending}>
            Turn into files
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Report({ imp }: { imp: CompilationImport }) {
  const user = useCurrentUser();
  const [materializing, setMaterializing] = useState(false);
  const r = imp.report;
  const original = originalOutcome(r);
  return (
    <section aria-labelledby="report-title" className="grid gap-3 rounded-2xl border bg-card p-4" data-testid="compilation-report">
      <h2 id="report-title" className="text-base font-semibold">
        {imp.status === "completed" ? "Done" : imp.status === "failed" ? "It didn’t finish" : "Cancelled"}
      </h2>
      {imp.error && <p className="text-sm text-destructive">{imp.error}</p>}
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {(
          [
            ["Made", r.created],
            ["Already in library", r.duplicates],
            ["Failed", r.failed],
            ["Excluded", r.excluded],
          ] as const
        ).map(([label, value]) => (
          <div key={label} className="grid gap-0.5 rounded-xl border bg-background/40 p-3">
            <dt className="text-xs text-muted-foreground">{label}</dt>
            <dd className="text-xl font-semibold tabular-nums">{value ?? 0}</dd>
          </div>
        ))}
      </dl>
      <p className="text-sm text-muted-foreground">{r.mode === "virtual" ? "Virtual tracks: they play their part of the original." : r.mode === "split" ? `Files in ${r.root ?? "the library"}.` : null}</p>
      {original.text && (
        <p className={cn("text-sm", original.kept ? "rounded-xl border border-warning/40 bg-warning/10 p-3" : "text-muted-foreground")} data-testid="report-original">
          The original: {original.text}.{original.kept ? " Nothing was archived or deleted; process the missing chapters again to finish." : ""}
        </p>
      )}
      {(r.unidentified ?? 0) > 0 && (
        <p className="text-sm text-muted-foreground" data-testid="report-unidentified">
          {r.unidentified} track{r.unidentified === 1 ? " has" : "s have"} no artist yet (“Unknown Artist”).{" "}
          {(r.recognition_queued ?? 0) > 0 ? (
            <>
              {r.recognition_queued} {r.recognition_queued === 1 ? "is" : "are"} queued for{" "}
              <Link href="/library/recognition" className="text-brand-text underline-offset-4 hover:underline">
                recognition
              </Link>
              .
            </>
          ) : r.mode === "virtual" ? (
            "Recognition listens to files, so they’re identified once the parts are turned into files; or edit them."
          ) : null}
        </p>
      )}
      <PlacementReport imp={imp} />
      {(r.retired_virtual ?? 0) > 0 && <p className="text-sm text-muted-foreground">{r.retired_virtual} virtual track{r.retired_virtual === 1 ? " was" : "s were"} replaced by the new files; playlists, likes and history moved to them.</p>}
      {r.materialized_into && (
        <p className="text-sm text-muted-foreground">
          The parts were turned into files by{" "}
          <Link href={`/compilations/${r.materialized_into}`} className="text-brand-text underline-offset-4 hover:underline">
            another import
          </Link>
          .
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {(imp.playlist_id || r.playlist_id) && (
          <Button asChild variant="outline">
            <Link href={`/playlists/${imp.playlist_id ?? r.playlist_id}`} data-testid="report-playlist">
              Open the playlist
            </Link>
          </Button>
        )}
        {imp.status === "completed" && imp.mode === "virtual" && !r.materialized_into && hasPermission(user, "library.manage") && (
          <Button variant="outline" onClick={() => setMaterializing(true)}>
            <FileAudio aria-hidden /> Turn into files…
          </Button>
        )}
      </div>
      {materializing && <MaterializeDialog imp={imp} onClose={() => setMaterializing(false)} />}
    </section>
  );
}

/** The compilation editor (`/compilations/[id]`). */
export function CompilationEditor({ id }: { id: string }) {
  const queryClient = useQueryClient();
  const formats = usePlaybackSettings((s) => s.formats);
  // Demo guests can edit chapters, not make tracks (they'd appear in everyone's library).
  const processDemo = useDemoRestriction("shared_changes");
  const options = useCompilationOptions().data;
  const providers = options?.tracklist_providers ?? [];
  const query = useQuery({
    queryKey: compilationKey(id),
    queryFn: () => compilationsApi.get(id),
    refetchInterval: (q) => (q.state.data && (q.state.data.status === "processing" || q.state.data.source.status === "downloading") ? 3000 : false),
  });
  const [drafts, setDrafts] = useState<DraftChapter[] | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [errors, setErrors] = useState<string[]>([]);
  const [fieldErrors, setFieldErrors] = useState<Record<number, Record<string, string>>>({});
  const [processing, setProcessing] = useState(false);
  const [playhead, setPlayhead] = useState(0);
  const [preview, setPreview] = useState<{ index: number | null; end: number } | null>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  const imp = query.data;
  const server = useMemo(() => (imp ? toDrafts(imp.chapters) : []), [imp]);
  const chapters = drafts ?? server;
  const dirty = drafts !== null;
  const durationMs = imp?.source.duration_ms ?? Math.max(0, ...chapters.map((c) => c.end_ms));
  const editable = Boolean(imp && (imp.status === "draft" || imp.status === "failed"));
  const problems = chapterProblems(chapters, imp?.source.duration_ms ?? null);

  // Unsaved changes: warn on reload or close, and before following a link inside the app.
  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    const onClick = (e: MouseEvent) => {
      const a = (e.target as HTMLElement | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!a || a.target === "_blank" || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey) return;
      if (new URL(a.href, window.location.href).origin !== window.location.origin) return;
      if (!window.confirm("You have unsaved chapter changes. Leave without saving?")) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    document.addEventListener("click", onClick, true);
    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      document.removeEventListener("click", onClick, true);
    };
  }, [dirty]);

  // Previews stop at the chapter's end.
  useEffect(() => {
    if (!preview) return;
    const t = window.setInterval(() => {
      const a = audioRef.current;
      if (!a) return;
      setPlayhead(Math.round(a.currentTime * 1000));
      if (a.currentTime * 1000 >= preview.end) {
        a.pause();
        setPreview(null);
      }
    }, 100);
    return () => window.clearInterval(t);
  }, [preview]);

  const applyResult = (r: CompilationResult) => {
    queryClient.setQueryData(compilationKey(id), r.compilation);
    setDrafts(null);
    setFieldErrors({});
    setWarnings(r.warnings);
    setErrors(r.errors);
  };
  const save = useMutation({
    mutationFn: () => compilationsApi.saveChapters(id, toPayload(chapters)),
    onSuccess: (r) => {
      applyResult(r);
      toast.success("Chapters saved.");
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) {
        setFieldErrors(chapterFieldErrors(e.fields));
        setErrors(Object.entries(e.fields).filter(([k]) => !/^chapters\.\d+/.test(k)).map(([, v]) => v[0]));
      } else toast.error(errorMessage(e, "Couldn’t save the chapters."));
    },
  });
  const fromSource = useMutation({
    mutationFn: (kind: "chapters" | "cue" | "description") => compilationsApi.fromSource(id, kind),
    onSuccess: applyResult,
    onError: (e) => toast.error(errorMessage(e, "Couldn’t use that chapter information.")),
  });
  const fromProvider = useMutation({
    mutationFn: (provider: string) => compilationsApi.fromProvider(id, provider),
    onSuccess: applyResult,
    onError: (e) => toast.error(errorMessage(e, "That module couldn’t give a tracklist.")),
  });
  const cancel = useMutation({
    mutationFn: () => compilationsApi.cancel(id),
    onSuccess: (saved) => queryClient.setQueryData(compilationKey(id), saved),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t cancel.")),
  });

  if (query.isPending) return <Skeleton className="mt-6 h-96" />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load this import" onRetry={() => void query.refetch()} />;
  const c = imp!;
  const stream = c.source.stream_url ? streamUrlWith(c.source.stream_url, { formats }) : null;
  const edit = (next: DraftChapter[]) => setDrafts(next);
  const update = (index: number, patch: Partial<DraftChapter>) => edit(chapters.map((ch, i) => (i === index ? { ...ch, ...patch } : ch)));
  const playSpan = (index: number | null, start: number, end: number) => {
    const a = audioRef.current;
    if (!a || !stream) return;
    usePlayerStore.getState().pause();
    if (!a.src.endsWith(stream)) a.src = stream;
    a.currentTime = start / 1000;
    setPlayhead(start);
    setPreview({ index, end });
    void a.play().catch(() => setPreview(null));
  };
  const stopPreview = () => {
    audioRef.current?.pause();
    setPreview(null);
  };
  const seek = (ms: number) => {
    setPlayhead(ms);
    const a = audioRef.current;
    if (a && preview) a.currentTime = ms / 1000;
  };
  const downloading = c.source.status === "downloading";
  const processBlock = processDemo ? processDemo : options?.enabled === false ? IMPORTER_OFF : downloading ? "The recording is still downloading." : dirty ? "Save the chapters first." : Object.keys(problems).length ? "Fix the chapters first." : chapters.filter((x) => !x.excluded).length === 0 ? "Add at least one chapter that isn’t excluded." : null;

  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid="compilation-editor">
      <PageHeader
        title={c.name}
        description={[c.source.title !== c.name ? c.source.title : null, c.source.duration_ms ? formatTime(c.source.duration_ms) : null, c.chapter_origin ? `Chapters from ${ORIGIN_LABELS[c.chapter_origin] ?? c.chapter_origin}` : null].filter(Boolean).join(" · ")}
        className="pb-0"
        actions={
          <span className="flex flex-wrap items-center gap-2">
            <ToneBadge tone={statusTone(c.status)}>{STATUS_LABELS[c.status] ?? c.status}</ToneBadge>
            {c.mode && <ToneBadge tone="neutral">{c.mode === "virtual" ? "Virtual tracks" : "Split into files"}</ToneBadge>}
          </span>
        }
      />

      {c.source.kind === "url" && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border bg-card p-3 text-sm" data-testid="compilation-source">
          <ToneBadge tone={c.source.status === "ready" ? "good" : c.source.status === "failed" ? "bad" : "warning"}>
            {c.source.status === "downloading" ? "Downloading" : c.source.status === "ready" ? "In your library" : "Failed"}
          </ToneBadge>
          <span className="min-w-0 flex-1 break-all text-muted-foreground">{c.source.url}</span>
          {c.source.error && <span className="basis-full text-destructive">{c.source.error}</span>}
          {c.source.download_job_id && (
            <Link href="/downloads" className="text-brand-text underline-offset-4 hover:underline">
              See downloads
            </Link>
          )}
        </div>
      )}

      {editable && <ReviewNotice imp={c} />}

      <DetailsForm key={`${c.name}|${c.album}|${c.album_artist}|${c.same_artist}`} imp={c} editable={editable} />

      {editable && providers.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="tracklist-providers">
          <span className="text-muted-foreground">Tracklists from modules:</span>
          {providers.map((p) => (
            <Button key={p.id} size="sm" variant="outline" disabled={fromProvider.isPending} onClick={() => fromProvider.mutate(p.id)}>
              Ask {p.name}
            </Button>
          ))}
        </div>
      )}

      {(c.source.has.chapters || c.source.has.cue || c.source.has.description) && editable && (
        <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="source-chapters">
          <span className="text-muted-foreground">Chapter information found with the recording:</span>
          {c.source.has.chapters && (
            <Button size="sm" variant="outline" disabled={fromSource.isPending} onClick={() => fromSource.mutate("chapters")}>
              Use its chapters
            </Button>
          )}
          {c.source.has.cue && (
            <Button size="sm" variant="outline" disabled={fromSource.isPending} onClick={() => fromSource.mutate("cue")}>
              Use the CUE sheet
            </Button>
          )}
          {c.source.has.description && (
            <Button size="sm" variant="outline" disabled={fromSource.isPending} onClick={() => fromSource.mutate("description")}>
              Use the description’s timestamps
            </Button>
          )}
        </div>
      )}

      <section aria-labelledby="timeline-title" className="grid gap-3 rounded-2xl border bg-card p-4">
        <div className="flex flex-wrap items-center gap-2">
          <h2 id="timeline-title" className="text-base font-semibold">
            Chapters
          </h2>
          <span className="text-sm text-muted-foreground">
            {chapters.length} chapter{chapters.length === 1 ? "" : "s"}
            {chapters.some((x) => x.excluded) ? `, ${chapters.filter((x) => x.excluded).length} excluded` : ""}
          </span>
        </div>
        {durationMs > 0 && (
          <Timeline chapters={chapters} durationMs={durationMs} playheadMs={playhead} previewing={Boolean(preview)} onChange={edit} onSeek={editable || stream ? seek : undefined} disabled={!editable} />
        )}
        <div className="flex flex-wrap items-center gap-2">
          <Label htmlFor="playhead" className="text-sm">
            Playhead
          </Label>
          <input
            id="playhead"
            type="range"
            min={0}
            max={Math.max(1, durationMs)}
            step={100}
            value={Math.min(playhead, durationMs)}
            onChange={(e) => seek(Number(e.target.value))}
            aria-valuetext={formatTime(playhead)}
            className="min-w-40 flex-1 accent-[var(--brand)]"
          />
          <span className="w-16 font-mono text-xs tabular-nums" aria-hidden>
            {formatTime(playhead)}
          </span>
          {stream &&
            (preview ? (
              <Button size="sm" variant="outline" onClick={stopPreview}>
                <Pause aria-hidden /> Stop
              </Button>
            ) : (
              <Button size="sm" variant="outline" onClick={() => playSpan(null, playhead, durationMs)}>
                <Play aria-hidden /> Play from here
              </Button>
            ))}
          {editable && (
            <Button size="sm" variant="outline" onClick={() => edit(addMarkerAt(chapters, playhead, durationMs))} data-testid="add-marker">
              <Plus aria-hidden /> Add marker at the playhead
            </Button>
          )}
        </div>
        {/* The preview player; the main player pauses while it plays. */}
        <audio ref={audioRef} preload="none" className="hidden" aria-hidden onPause={() => setPreview(null)} />

        <Messages warnings={warnings} errors={errors} />

        {chapters.length === 0 ? (
          <p className="text-sm text-muted-foreground">No chapters yet. Paste a tracklist, use the chapter information found with the recording, or detect the boundaries below.</p>
        ) : (
          <div className="min-w-0 overflow-x-auto rounded-xl border [contain:paint]" role="region" aria-label="Chapter table" tabIndex={0}>
            <table className="w-full min-w-[56rem] text-sm" data-testid="chapter-table">
              <thead className="bg-muted/50 text-left text-xs">
                <tr>
                  <th scope="col" className="px-2 py-2 font-medium">#</th>
                  <th scope="col" className="px-2 py-2 font-medium">Start</th>
                  <th scope="col" className="px-2 py-2 font-medium">End</th>
                  <th scope="col" className="px-2 py-2 font-medium">Title</th>
                  <th scope="col" className="px-2 py-2 font-medium">Artist</th>
                  <th scope="col" className="px-2 py-2 font-medium">Album</th>
                  <th scope="col" className="px-2 py-2 font-medium">Exclude</th>
                  <th scope="col" className="px-2 py-2 font-medium">Status</th>
                  <th scope="col" className="px-2 py-2 font-medium">
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {chapters.map((ch, i) => {
                  const n = i + 1;
                  const errs = fieldErrors[i] ?? {};
                  return (
                    <tr key={ch.key} className={cn("border-t align-top", ch.excluded && "text-muted-foreground", preview?.index === i && "bg-brand/5")} data-testid="chapter-row">
                      <td className="px-2 py-2 tabular-nums">{n}</td>
                      <td className="px-2 py-1.5">
                        <TimeInput value={ch.start_ms} label={`Chapter ${n} start`} disabled={!editable} error={errs.start_ms} onCommit={(ms) => edit(setTime(chapters, i, "start", ms, durationMs))} />
                      </td>
                      <td className="px-2 py-1.5">
                        <TimeInput value={ch.end_ms} label={`Chapter ${n} end`} disabled={!editable} error={errs.end_ms ?? problems[i]} onCommit={(ms) => edit(setTime(chapters, i, "end", ms, durationMs))} />
                      </td>
                      <td className="px-2 py-1.5">
                        <Input value={ch.title ?? ""} onChange={(e) => update(i, { title: e.target.value })} aria-label={`Chapter ${n} title`} className="h-8 min-w-40" disabled={!editable} maxLength={500} />
                        {errs.title && <span className="text-[0.7rem] text-destructive">{errs.title}</span>}
                      </td>
                      <td className="px-2 py-1.5">
                        <Input value={ch.artist ?? ""} onChange={(e) => update(i, { artist: e.target.value })} aria-label={`Chapter ${n} artist`} className="h-8 min-w-32" disabled={!editable} maxLength={500} />
                      </td>
                      <td className="px-2 py-1.5">
                        <Input value={ch.album ?? ""} onChange={(e) => update(i, { album: e.target.value })} aria-label={`Chapter ${n} album`} className="h-8 min-w-28" disabled={!editable} maxLength={500} />
                      </td>
                      <td className="px-2 py-2">
                        <Checkbox checked={ch.excluded} onCheckedChange={(v) => update(i, { excluded: v === true })} aria-label={`Exclude chapter ${n}`} disabled={!editable} />
                      </td>
                      <td className="px-2 py-2">
                        <span className="flex flex-col items-start gap-1">
                          {ch.uncertain && <ToneBadge tone="warning">Uncertain</ToneBadge>}
                          {ch.status && c.status !== "draft" && <ToneBadge tone={statusTone(ch.status)}>{CHAPTER_STATUS_LABELS[ch.status] ?? ch.status}</ToneBadge>}
                          {ch.track_id && (
                            <Link href={`/tracks/${ch.track_id}`} className="text-xs text-brand-text underline-offset-4 hover:underline">
                              Open track
                            </Link>
                          )}
                          {ch.error && <span className="text-xs text-destructive">{ch.error}</span>}
                        </span>
                      </td>
                      <td className="px-2 py-1.5">
                        <span className="flex gap-0.5">
                          {stream && (
                            <Button size="icon-sm" variant="ghost" aria-label={preview?.index === i ? `Stop chapter ${n}` : `Preview chapter ${n}`} onClick={() => (preview?.index === i ? stopPreview() : playSpan(i, ch.start_ms, ch.end_ms))}>
                              {preview?.index === i ? <Pause aria-hidden /> : <Play aria-hidden />}
                            </Button>
                          )}
                          {editable && (
                            <>
                              <Button size="icon-sm" variant="ghost" aria-label={`Split chapter ${n} at the playhead`} disabled={playhead <= ch.start_ms || playhead >= ch.end_ms} onClick={() => edit(splitAt(chapters, i, playhead))}>
                                <Scissors aria-hidden />
                              </Button>
                              <Button size="icon-sm" variant="ghost" aria-label={`Merge chapter ${n} with the next`} disabled={i === chapters.length - 1} onClick={() => edit(mergeWithNext(chapters, i))}>
                                <Merge aria-hidden />
                              </Button>
                              <Button size="icon-sm" variant="ghost" className="text-destructive" aria-label={`Remove chapter ${n}`} onClick={() => edit(chapters.filter((_, j) => j !== i))}>
                                <Trash2 aria-hidden />
                              </Button>
                            </>
                          )}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2">
          {editable && (
            <>
              <Button onClick={() => save.mutate()} disabled={!dirty || save.isPending} data-testid="save-chapters">
                {save.isPending ? "Saving…" : "Save chapters"}
              </Button>
              {dirty && (
                <Button
                  variant="ghost"
                  onClick={() => {
                    setDrafts(null);
                    setFieldErrors({});
                  }}
                >
                  <RotateCcw aria-hidden /> Discard changes
                </Button>
              )}
              <Button variant="outline" className="ml-auto" disabled={Boolean(processBlock)} onClick={() => setProcessing(true)} aria-describedby={processBlock ? "process-block" : undefined} data-testid="process-button">
                <Combine aria-hidden /> Make the tracks…
              </Button>
            </>
          )}
          {c.status === "processing" && (
            <Button variant="outline" className="ml-auto" onClick={() => cancel.mutate()} disabled={cancel.isPending}>
              Cancel processing
            </Button>
          )}
        </div>
        {editable && processBlock && (
          <p id="process-block" className="text-xs text-muted-foreground" data-testid="process-block">
            {processBlock}
          </p>
        )}
      </section>

      {c.status === "processing" && (
        <p role="status" className="rounded-xl border bg-card p-3 text-sm" data-testid="compilation-processing">
          Making the tracks: {c.chapters.filter((x) => x.status !== "pending" && !x.excluded).length} of {c.chapters.filter((x) => !x.excluded).length} done. You can leave this page; it carries on.
        </p>
      )}
      {(c.status === "completed" || c.status === "cancelled" || (c.status === "failed" && Object.keys(c.report).length > 0)) && <Report imp={c} />}
      {c.status === "failed" && Object.keys(c.report).length === 0 && c.error && <p className="text-sm text-destructive">{c.error}</p>}

      {editable && (
        <div className="grid gap-4 lg:grid-cols-2">
          <section aria-labelledby="paste-title" className="grid content-start gap-3 rounded-2xl border bg-card p-4">
            <h2 id="paste-title" className="text-base font-semibold">
              Paste a tracklist
            </h2>
            <PasteTracklist imp={c} onResult={applyResult} disabled={!editable} />
          </section>
          <section aria-labelledby="detect-title" className="grid content-start gap-3 rounded-2xl border bg-card p-4">
            <h2 id="detect-title" className="text-base font-semibold">
              Detect the boundaries
            </h2>
            <DetectBoundaries imp={c} onResult={applyResult} disabled={!editable} ffmpeg={options?.ffmpeg} />
          </section>
        </div>
      )}

      {c.source.track_id && (
        <p className="text-xs text-muted-foreground">
          <Link href={`/tracks/${c.source.track_id}`} className="inline-flex items-center gap-1 underline-offset-4 hover:underline">
            The original recording <ExternalLink className="size-3" aria-hidden />
          </Link>
        </p>
      )}
      {processing && (
        <ProcessDialog
          imp={c}
          onClose={() => setProcessing(false)}
          onStarted={(started) => {
            setProcessing(false);
            queryClient.setQueryData(compilationKey(id), started);
            toast.success("Making the tracks…");
          }}
        />
      )}
    </div>
  );
}
