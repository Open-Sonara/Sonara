"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { Link2, Search } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { DemoAware } from "@/components/demo/demo-reason";
import { AfterMatchField } from "@/components/imports/after-match-field";
import { LibraryTrackLink } from "@/components/inbox/inbox-shared";
import { NewSubscriptionDialog } from "@/components/subscriptions/new-subscription-dialog";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { servicesApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { ImportAfterMatch, LinkPreview } from "@/lib/api/types";
import { linkError, MATCH_LABELS, previewSummary, providerName, searchableProviders } from "@/lib/services/services";
import { cn } from "@/lib/utils";
import { formatDuration } from "@/lib/utils/format";

function ExternalArt({ src, className }: { src: string | null; className?: string }) {
  const [failed, setFailed] = useState(false);
  if (!src || failed) return <div aria-hidden className={cn("rounded-lg bg-muted", className)} />;
  // eslint-disable-next-line @next/next/no-img-element -- artwork from the service's own image host (allowed by the CSP)
  return <img src={src} alt="" className={cn("rounded-lg object-cover", className)} onError={() => setFailed(true)} loading="lazy" referrerPolicy="no-referrer" />;
}

function Preview({ preview }: { preview: LinkPreview }) {
  const router = useRouter();
  const [name, setName] = useState(preview.name);
  const [afterMatch, setAfterMatch] = useState<ImportAfterMatch>("match");
  const [subscribing, setSubscribing] = useState(false);
  const start = useMutation({
    mutationFn: () => servicesApi.importLink(preview.url, name.trim() || undefined, afterMatch),
    onSuccess: (batch) => {
      toast.success(`Importing “${batch.name}”. Review the matches next.`);
      router.push(`/imports/${batch.batch_id}`);
    },
    onError: (error) => toast.error(linkError(error).message),
  });
  return (
    <div className="grid min-w-0 gap-4 rounded-2xl border bg-background/40 p-4" data-testid="link-preview">
      <div className="flex min-w-0 flex-wrap items-start gap-4">
        <ExternalArt src={preview.artwork_url} className="size-24 shrink-0" />
        <div className="grid min-w-0 flex-1 basis-56 gap-1">
          <p className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
            {preview.provider === "feeds" ? "Feed" : `${providerName(preview.provider)} · ${preview.kind}`}
          </p>
          <p className="text-lg font-semibold break-words">{preview.name}</p>
          {preview.owner && <p className="text-sm text-muted-foreground">by {preview.owner}</p>}
          <p className="text-sm" data-testid="link-preview-summary">
            {previewSummary(preview)}
          </p>
        </div>
      </div>
      {preview.items.length > 0 && (
        <ol className="grid max-h-[28rem] gap-1.5 overflow-y-auto pr-1" aria-label="Tracks at the link" tabIndex={0}>
          {preview.items.map(({ track, match }, i) => (
            <li key={`${track.id}-${i}`} className="grid min-w-0 gap-1 rounded-xl border bg-card px-3 py-2" data-testid="link-preview-track">
              <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
                <div className="grid min-w-0 flex-1 basis-48">
                  <span className="truncate text-sm font-medium">{track.title}</span>
                  <span className="truncate text-xs text-muted-foreground">{[track.artists.join(", "), track.album, track.duration_ms ? formatDuration(track.duration_ms / 1000) : null].filter(Boolean).join(" · ")}</span>
                </div>
                <span
                  className={cn(
                    "rounded-full border px-2 py-px text-[0.7rem]",
                    match.status === "matched" ? "border-success/50 text-success" : match.status === "review" ? "border-warning/50 text-warning" : "text-muted-foreground",
                  )}
                >
                  {MATCH_LABELS[match.status] ?? match.status}
                </span>
                {match.track_id && <LibraryTrackLink trackId={match.track_id}>Show</LibraryTrackLink>}
              </div>
              {track.preview_url && <audio controls preload="none" src={track.preview_url} className="h-8 w-full max-w-sm" aria-label={`Preview of ${track.title}`} />}
            </li>
          ))}
        </ol>
      )}
      {preview.importable ? (
        <form
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            start.mutate();
          }}
        >
          <AfterMatchField value={afterMatch} onChange={setAfterMatch} youtube={preview.provider === "youtube"} />
          <div className="flex flex-wrap items-end gap-2">
            <FormField label="Import as" className="min-w-56 flex-1">
              {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={200} />}
            </FormField>
            <Button type="submit" disabled={start.isPending} data-testid="link-import-start">
              {start.isPending ? "Starting…" : "Import once"}
            </Button>
          </div>
          {preview.subscribable && (
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-dashed p-3 text-sm" data-testid="link-subscribe-offer">
              <p className="min-w-0 flex-1 basis-64 text-muted-foreground">
                Want Sonara to keep following it instead? A subscription checks this {preview.provider === "feeds" ? "feed" : preview.kind === "artist" ? "channel" : "playlist"} on a schedule and adds what’s new.
              </p>
              <DemoAware feature="outbound">
                {(demo) => (
                  <Button type="button" variant="outline" size="sm" onClick={() => setSubscribing(true)} disabled={demo.disabled} aria-describedby={demo["aria-describedby"]}>
                    Subscribe instead
                  </Button>
                )}
              </DemoAware>
            </div>
          )}
        </form>
      ) : (
        <p className="text-sm text-muted-foreground">This link can be looked at, but not imported as a playlist.</p>
      )}
      {/* Outside the import form: the dialog's own form would otherwise submit this one too (React events bubble through portals). */}
      <NewSubscriptionDialog open={subscribing} onOpenChange={setSubscribing} initialUrl={preview.url} initialName={name.trim() || preview.name} />
    </div>
  );
}

function CatalogSearch({ onUse }: { onUse: (url: string) => void }) {
  const providers = useQuery({ queryKey: ["integrations", "providers"], queryFn: servicesApi.providers });
  const options = searchableProviders(providers.data?.items ?? []);
  const [provider, setProvider] = useState<string>("");
  const [q, setQ] = useState("");
  const chosen = provider || options[0]?.id || "";
  const search = useMutation({ mutationFn: () => servicesApi.search(chosen, q.trim()), onError: (error) => toast.error(linkError(error).message || errorMessage(error)) });
  if (options.length === 0) return null;
  return (
    <details className="group rounded-xl border bg-background/40 p-3" data-testid="catalog-search">
      <summary className="cursor-pointer text-sm font-medium">Search a catalog instead</summary>
      <form
        className="mt-3 flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (q.trim()) search.mutate();
        }}
      >
        <FormField label="Service" className="w-44">
          {(control) => <SelectField {...control} value={chosen} onValueChange={setProvider} options={options.map((p) => ({ value: p.id, label: p.name }))} />}
        </FormField>
        <FormField label="Search for a track" className="min-w-48 flex-1">
          {(control) => <Input {...control} value={q} onChange={(e) => setQ(e.target.value)} maxLength={200} />}
        </FormField>
        <Button type="submit" variant="outline" disabled={!q.trim() || search.isPending}>
          <Search aria-hidden /> {search.isPending ? "Searching…" : "Search"}
        </Button>
      </form>
      {search.data && (
        <ul className="mt-3 grid gap-1.5" aria-label="Results">
          {search.data.items.length === 0 ? (
            <li className="text-sm text-muted-foreground">Nothing found.</li>
          ) : (
            search.data.items.map((t) => (
              <li key={`${t.provider}-${t.id}`} className="flex min-w-0 flex-wrap items-center gap-2 rounded-lg border bg-card px-3 py-2">
                <div className="grid min-w-0 flex-1 basis-48">
                  <span className="truncate text-sm font-medium">{t.title}</span>
                  <span className="truncate text-xs text-muted-foreground">{[t.artists?.join(", "), t.album, t.release_year].filter(Boolean).join(" · ")}</span>
                </div>
                {t.url && (
                  <Button size="sm" variant="ghost" onClick={() => onUse(t.url!)} aria-label={`Use the link to ${t.title}`}>
                    <Link2 aria-hidden /> Use this link
                  </Button>
                )}
              </li>
            ))
          )}
        </ul>
      )}
    </details>
  );
}

/** Paste a link from any supported service: see what it is and how it matches your library, then import it. */
export function LinkImport() {
  const [url, setUrl] = useState("");
  const resolve = useMutation({ mutationFn: (link: string) => servicesApi.resolve(link) });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (url.trim()) resolve.mutate(url.trim());
  };
  const err = resolve.isError ? linkError(resolve.error) : null;
  return (
    <section aria-labelledby="link-import-title" className="grid min-w-0 gap-3 rounded-3xl border bg-card p-5 md:p-6" data-testid="link-import">
      <header className="grid gap-1">
        <h2 id="link-import-title" className="text-base font-semibold tracking-tight">
          Import from a link
        </h2>
        <p className="text-sm text-muted-foreground text-pretty" data-testid="link-import-hint">
          Paste a playlist, album, artist or track link from Spotify, YouTube, TIDAL, SoundCloud, Deezer, Apple Music, MusicBrainz, Jamendo or the Internet Archive, or any
          feed address (RSS, Atom or podcast). You see what it contains and what you already have before anything is imported.
        </p>
      </header>
      <form onSubmit={submit} className="flex flex-wrap items-end gap-2">
        <FormField label="Link" className="min-w-56 flex-1">
          {(control) => <Input {...control} type="url" inputMode="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" autoComplete="off" spellCheck={false} data-testid="link-import-url" />}
        </FormField>
        <Button type="submit" disabled={!url.trim() || resolve.isPending} data-testid="link-import-preview">
          {resolve.isPending ? "Looking…" : "Preview"}
        </Button>
      </form>
      {resolve.isPending && <Skeleton className="h-32" />}
      {err && (
        <p role="alert" className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="link-import-error">
          {err.message}{" "}
          {err.settingsLink && (
            <Link href="/settings/integrations" className="font-medium underline underline-offset-4">
              Open Settings → Integrations
            </Link>
          )}
        </p>
      )}
      {resolve.data && !resolve.isPending && <Preview key={resolve.data.url} preview={resolve.data} />}
      <CatalogSearch
        onUse={(link) => {
          setUrl(link);
          resolve.mutate(link);
        }}
      />
    </section>
  );
}
