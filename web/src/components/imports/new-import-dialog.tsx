"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, FileUp, Upload } from "lucide-react";
import { useRef, useState, type DragEvent, type FormEvent } from "react";
import { FormAlert } from "@/components/auth/form-alert";
import { DemoAware } from "@/components/demo/demo-reason";
import { AfterMatchField } from "@/components/imports/after-match-field";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { importsApi, spotifyApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { ImportAfterMatch, PlaylistImport } from "@/lib/api/types";
import { isSpotifyPlaylistLink, spotifyAccountState, spotifyErrorMessage, type SpotifyAccountState } from "@/lib/integrations/spotify";
import { serviceSettingsHref } from "@/lib/services/services";
import { formatBytes } from "@/lib/utils/format";
import { cn } from "@/lib/utils";

export const MAX_IMPORT_BYTES = 10 * 1024 * 1024;
export const MAX_IMPORT_TRACKS = 10_000;
const ACCEPT = ".json,.csv,.tsv,.m3u,.m3u8,.txt";

type Tab = "file" | "text" | "youtube" | "spotify";

/** Every form asks the same question: what to do with the tracks that aren't in your library. */
interface NextStep {
  afterMatch: ImportAfterMatch;
  onAfterMatch: (value: ImportAfterMatch) => void;
}
type FormProps = { onCreated: (items: PlaylistImport[]) => void } & NextStep;

function Formats() {
  return (
    <ul className="grid gap-1 text-xs text-muted-foreground">
      <li>
        <span className="font-medium text-foreground">Spotify data export</span>: <code>Playlist1.json</code> (one import per playlist) or{" "}
        <code>YourLibrary.json</code>
      </li>
      <li>
        <span className="font-medium text-foreground">CSV</span>: Exportify files, or columns <code>title</code>, <code>artist</code>,{" "}
        <code>album</code>, <code>duration</code>, <code>isrc</code>
      </li>
      <li>
        <span className="font-medium text-foreground">M3U / M3U8</span>, Sonara’s JSON export, or plain text (one track per line)
      </li>
      <li>Up to 10 MB and 10,000 tracks per file.</li>
    </ul>
  );
}

function FileImport({ onCreated, afterMatch, onAfterMatch }: FormProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const upload = useMutation({
    mutationFn: () => importsApi.uploadFile(file!, name.trim() || undefined, afterMatch),
    onSuccess: (result) => onCreated(result.items),
    onError: (err) => setError(isApiError(err) ? (err.fieldErrors.file ?? err.message) : errorMessage(err)),
  });

  const choose = (picked: File | null | undefined) => {
    setError(null);
    if (!picked) return;
    if (picked.size > MAX_IMPORT_BYTES) {
      setFile(null);
      setError(`That file is ${formatBytes(picked.size)}; the limit is 10 MB.`);
      return;
    }
    setFile(picked);
  };

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    choose(event.dataTransfer.files?.[0]);
  };

  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        if (!file) return setError("Choose a file to import.");
        upload.mutate();
      }}
    >
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={cn(
          "grid justify-items-center gap-2 rounded-xl border border-dashed p-6 text-center transition-colors duration-150",
          dragging ? "border-brand bg-brand/5" : "bg-background/40",
        )}
      >
        <FileUp className="size-6 text-muted-foreground" aria-hidden />
        {file ? (
          <p className="text-sm">
            <span className="font-medium">{file.name}</span> <span className="text-muted-foreground">· {formatBytes(file.size)}</span>
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">Drop a file here, or</p>
        )}
        <Button type="button" variant="outline" size="sm" onClick={() => inputRef.current?.click()}>
          <Upload aria-hidden /> {file ? "Choose another file" : "Choose a file"}
        </Button>
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPT}
          className="sr-only"
          aria-label="Playlist file"
          data-testid="import-file-input"
          onChange={(e) => choose(e.target.files?.[0])}
        />
      </div>
      <FormAlert>{error}</FormAlert>
      <FormField label="Name" optional hint="Defaults to the playlist name in the file.">
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} />}
      </FormField>
      <Formats />
      <AfterMatchField value={afterMatch} onChange={onAfterMatch} />
      <DialogFooter>
        <Button type="submit" disabled={upload.isPending || !file}>
          {upload.isPending ? "Uploading…" : "Import file"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function TextImport({ onCreated, afterMatch, onAfterMatch }: FormProps) {
  const [name, setName] = useState("");
  const [text, setText] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const lines = text.split(/\r?\n/).filter((l) => l.trim()).length;
  const create = useMutation({
    mutationFn: () => importsApi.text({ name: name.trim(), text, after_match: afterMatch }),
    onSuccess: (created) => onCreated([created]),
    onError: (err) => setErrors(isApiError(err) && Object.keys(err.fields).length ? err.fieldErrors : { form: errorMessage(err) }),
  });
  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        const next: Record<string, string> = {};
        if (!name.trim()) next.name = "Give the import a name.";
        if (lines === 0) next.text = "Paste at least one track.";
        else if (lines > MAX_IMPORT_TRACKS) next.text = `Up to ${MAX_IMPORT_TRACKS.toLocaleString()} tracks per import.`;
        setErrors(next);
        if (Object.keys(next).length === 0) create.mutate();
      }}
    >
      <FormAlert>{errors.form}</FormAlert>
      <FormField label="Name" error={errors.name}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} />}
      </FormField>
      <FormField
        label="Tracks"
        error={errors.text}
        hint={`${lines.toLocaleString()} line${lines === 1 ? "" : "s"}. One per line: “Artist - Title”, “Title by Artist”, or a Spotify track link.`}
      >
        {(control) => (
          <Textarea
            {...control}
            value={text}
            onChange={(e) => setText(e.target.value)}
            className="min-h-40 font-mono text-sm"
            placeholder={"Nova Lines - Afterglow\nLow Tide by Kestrel"}
            spellCheck={false}
          />
        )}
      </FormField>
      <AfterMatchField value={afterMatch} onChange={onAfterMatch} />
      <DialogFooter>
        <Button type="submit" disabled={create.isPending}>
          {create.isPending ? "Importing…" : "Import list"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function YoutubeImport({ onCreated, afterMatch, onAfterMatch }: FormProps) {
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [limit, setLimit] = useState<number>(Number.NaN);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const create = useMutation({
    mutationFn: () => importsApi.youtube({ url: url.trim(), name: name.trim() || undefined, limit: Number.isFinite(limit) ? limit : undefined, after_match: afterMatch }),
    onSuccess: (created) => onCreated([created]),
    onError: (err) => setErrors(isApiError(err) && Object.keys(err.fields).length ? err.fieldErrors : { form: errorMessage(err) }),
  });
  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        const next: Record<string, string> = {};
        if (!/^https?:\/\/(www\.|m\.|music\.)?(youtube\.com|youtu\.be)\//i.test(url.trim())) next.url = "Paste a YouTube or YouTube Music playlist or channel link.";
        if (Number.isFinite(limit) && (limit < 1 || limit > MAX_IMPORT_TRACKS)) next.limit = `Use 1–${MAX_IMPORT_TRACKS.toLocaleString()}.`;
        setErrors(next);
        if (Object.keys(next).length === 0) create.mutate();
      }}
    >
      <FormAlert>{errors.form}</FormAlert>
      <FormField label="Playlist or channel link" error={errors.url}>
        {(control) => <Input {...control} value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://www.youtube.com/playlist?list=…" inputMode="url" />}
      </FormField>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="Name" optional hint="Defaults to the playlist’s title.">
          {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} />}
        </FormField>
        <FormField label="Track limit" optional error={errors.limit} hint="Newest first for channels.">
          {(control) => <NumberInput {...control} value={limit} onValueChange={setLimit} />}
        </FormField>
      </div>
      <p className="text-xs text-muted-foreground">
        Sonara reads only titles and artists to match against your library. Downloading anything that isn’t found requires an administrator to authorize the playlist or channel.
      </p>
      <AfterMatchField value={afterMatch} onChange={onAfterMatch} youtube />
      <DialogFooter>
        <DemoAware feature="outbound" className="justify-end">
          {(demo) => (
            <Button type="submit" disabled={create.isPending || demo.disabled} aria-describedby={demo["aria-describedby"]}>
              {create.isPending ? "Reading playlist…" : "Import from YouTube"}
            </Button>
          )}
        </DemoAware>
      </DialogFooter>
    </form>
  );
}

function SpotifyExportSteps({ onUpload, connected }: { onUpload: () => void; connected: boolean }) {
  return (
    <section className="grid gap-3" aria-labelledby="spotify-export-title">
      <h3 id="spotify-export-title" className="text-sm font-medium">
        {connected ? "Playlists you follow: upload a data export" : "Upload your Spotify data export"}
      </h3>
      <p className="text-muted-foreground">
        {connected
          ? "Spotify doesn’t let apps read playlists you only follow. Your account data export contains all of them (metadata only, never audio)."
          : "Without a Spotify connection, Sonara imports playlists from your account data export. It contains metadata only, never audio, and includes playlists you follow."}
      </p>
      <ol className="grid list-decimal gap-2 pl-5 text-muted-foreground">
        <li>
          Open{" "}
          <a href="https://www.spotify.com/account/privacy/" target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 font-medium text-foreground underline-offset-4 hover:underline">
            spotify.com/account/privacy <ExternalLink className="size-3" aria-hidden />
          </a>{" "}
          and request <span className="font-medium text-foreground">Account data</span>.
        </li>
        <li>Spotify emails a download link, usually within a few days. Unzip the archive.</li>
        <li>
          Upload <code className="text-foreground">Playlist1.json</code> (every playlist becomes its own import) or <code className="text-foreground">YourLibrary.json</code> (your liked songs).
        </li>
      </ol>
      <p className="text-muted-foreground">
        Prefer something quicker? A CSV from{" "}
        <a href="https://exportify.net" target="_blank" rel="noopener noreferrer" className="font-medium text-foreground underline-offset-4 hover:underline">
          Exportify
        </a>{" "}
        works too.
      </p>
      <div className="flex justify-end">
        <Button type="button" variant={connected ? "outline" : "default"} onClick={onUpload}>
          <Upload aria-hidden /> Upload an export
        </Button>
      </div>
    </section>
  );
}

function SpotifyLinkImport({ onCreated, afterMatch, onAfterMatch }: FormProps) {
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const create = useMutation({
    mutationFn: () => importsApi.spotify({ url: url.trim(), name: name.trim() || undefined, after_match: afterMatch }),
    onSuccess: (created) => onCreated([created]),
    onError: (err) => {
      const fields = isApiError(err) ? err.fieldErrors : {};
      if (fields.url) setErrors({ url: spotifyErrorMessage(err, "") });
      else setErrors({ form: spotifyErrorMessage(err, "Couldn’t read that Spotify playlist.") });
    },
  });
  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        const next: Record<string, string> = {};
        if (!isSpotifyPlaylistLink(url)) next.url = "Paste a Spotify playlist link, e.g. https://open.spotify.com/playlist/….";
        setErrors(next);
        if (Object.keys(next).length === 0) create.mutate();
      }}
    >
      <FormAlert>{errors.form}</FormAlert>
      <FormField
        label="Spotify playlist link"
        error={errors.url}
        hint="Works for playlists you own or collaborate on (Spotify’s API rules since 2026)."
      >
        {(control) => (
          <Input {...control} value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://open.spotify.com/playlist/…" inputMode="url" />
        )}
      </FormField>
      <FormField label="Name" optional hint="Defaults to the playlist’s name on Spotify.">
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} />}
      </FormField>
      <AfterMatchField value={afterMatch} onChange={onAfterMatch} />
      <DialogFooter>
        <Button type="submit" disabled={create.isPending}>
          {create.isPending ? "Reading playlist…" : "Import from Spotify"}
        </Button>
      </DialogFooter>
    </form>
  );
}

const CONNECT_NOTES: Record<Exclude<SpotifyAccountState, "connected">, { text: string; action: string }> = {
  not_configured: {
    text: "Importing by link needs a Spotify app, which an administrator sets up in Settings → Integrations.",
    action: "Open Settings → Integrations",
  },
  disconnected: {
    text: "Connect your Spotify account to import playlists you own or collaborate on straight from a link.",
    action: "Connect Spotify",
  },
  error: {
    text: "Your Spotify connection stopped working. Reconnect it to import by link again.",
    action: "Reconnect Spotify",
  },
};

function SpotifyImport({ onCreated, onUpload, onNavigate, afterMatch, onAfterMatch }: FormProps & { onUpload: () => void; onNavigate: () => void }) {
  const status = useQuery({ queryKey: queryKeys.spotifyStatus, queryFn: spotifyApi.status });
  const state: SpotifyAccountState | null = status.data ? spotifyAccountState(status.data) : null;
  const connected = state === "connected";
  return (
    <div className="grid gap-5 text-sm" data-testid="spotify-import">
      {status.isPending ? (
        <Skeleton className="h-24" />
      ) : connected ? (
        <SpotifyLinkImport onCreated={onCreated} afterMatch={afterMatch} onAfterMatch={onAfterMatch} />
      ) : (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-background/40 p-3" data-testid="spotify-not-connected">
          <p className="min-w-0 flex-1 basis-56">
            {state ? CONNECT_NOTES[state].text : "Couldn’t check your Spotify connection. You can manage it in Settings → Integrations."}
          </p>
          <Button asChild size="sm" variant="outline">
            <Link href={serviceSettingsHref("spotify")} onClick={onNavigate}>
              {state ? CONNECT_NOTES[state].action : "Open Settings → Integrations"}
            </Link>
          </Button>
        </div>
      )}
      {!status.isPending && <SpotifyExportSteps onUpload={onUpload} connected={connected} />}
    </div>
  );
}

export function NewImportDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-xl">{open && <NewImportBody onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function NewImportBody({ onDone }: { onDone: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [tab, setTab] = useState<Tab>("file");
  const [created, setCreated] = useState<PlaylistImport[] | null>(null);
  const [afterMatch, setAfterMatch] = useState<ImportAfterMatch>("match");
  const next = { afterMatch, onAfterMatch: setAfterMatch };

  const onCreated = (items: PlaylistImport[]) => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.imports });
    if (items.length === 1) {
      onDone();
      router.push(`/imports/${items[0].id}`);
    } else {
      setCreated(items);
    }
  };

  if (created) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>{created.length} imports created</DialogTitle>
          <DialogDescription>Each playlist in the file is matched separately. Open one to review it.</DialogDescription>
        </DialogHeader>
        <ul className="grid gap-1">
          {created.map((item) => (
            <li key={item.id}>
              <Link href={`/imports/${item.id}`} onClick={onDone} className="flex items-center justify-between gap-3 rounded-lg px-3 py-2 text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
                <span className="truncate font-medium">{item.name}</span>
                <span className="shrink-0 text-xs text-muted-foreground">{item.total.toLocaleString()} tracks</span>
              </Link>
            </li>
          ))}
        </ul>
        <DialogFooter>
          <Button onClick={onDone}>Done</Button>
        </DialogFooter>
      </>
    );
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>New import</DialogTitle>
        <DialogDescription>
          Brings a playlist in once, as it is today: Sonara matches each track against your library, you review the uncertain ones, then it becomes a Sonara playlist.
          Nothing is downloaded unless you choose it below.
        </DialogDescription>
      </DialogHeader>
      <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)} className="min-w-0 gap-4">
        <TabsList className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden">
          <TabsTrigger value="file" className="flex-none">Upload a file</TabsTrigger>
          <TabsTrigger value="text" className="flex-none">Paste a list</TabsTrigger>
          <TabsTrigger value="youtube" className="flex-none">YouTube</TabsTrigger>
          <TabsTrigger value="spotify" className="flex-none">Spotify</TabsTrigger>
        </TabsList>
        <TabsContent value="file">
          <FileImport onCreated={onCreated} {...next} />
        </TabsContent>
        <TabsContent value="text">
          <TextImport onCreated={onCreated} {...next} />
        </TabsContent>
        <TabsContent value="youtube">
          <YoutubeImport onCreated={onCreated} {...next} />
        </TabsContent>
        <TabsContent value="spotify">
          <SpotifyImport onCreated={onCreated} onUpload={() => setTab("file")} onNavigate={onDone} {...next} />
        </TabsContent>
      </Tabs>
    </>
  );
}
