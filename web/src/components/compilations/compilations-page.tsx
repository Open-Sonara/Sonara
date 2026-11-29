"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Library, Link2, Plus, Search, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { ToneBadge } from "@/components/ui/tone-badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { compilationsApi, searchApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { CompilationImport } from "@/lib/api/types";
import { formatTime, STATUS_LABELS } from "@/lib/compilations/compilations";
import { formatDateTime } from "@/lib/utils/format";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { IMPORTER_OFF, useCompilationOptions } from "./use-compilation-options";

/** Shown while Settings → Compilations has the importer turned off. */
export function ImporterOff() {
  const canConfigure = hasPermission(useCurrentUser(), "library.manage");
  return (
    <p role="status" className="rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="compilations-off">
      {IMPORTER_OFF} Existing imports stay here, but new ones can’t be started or processed.{" "}
      {canConfigure && (
        <Link href="/settings/compilations" className="font-medium text-brand-text underline-offset-4 hover:underline">
          Settings → Compilations
        </Link>
      )}
    </p>
  );
}

export const COMPILATIONS_KEY = ["compilations", "list"] as const;

function NewImportDialog({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [tab, setTab] = useState("track");
  const [q, setQ] = useState("");
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const tracks = useQuery({ queryKey: ["search", "compilation-source", q], queryFn: ({ signal }) => searchApi.search(q, 10, signal), enabled: tab === "track" && q.trim().length >= 2 });
  const create = useMutation({
    mutationFn: (body: { track_id: string } | { url: string }) => compilationsApi.create(body, name.trim() || undefined),
    onSuccess: (imp) => {
      void queryClient.invalidateQueries({ queryKey: ["compilations"] });
      onClose();
      router.push(`/compilations/${imp.id}`);
    },
    onError: (e) => setProblem(isApiError(e) && Object.keys(e.fields).length ? Object.values(e.fields)[0]?.[0] ?? errorMessage(e) : errorMessage(e, "Couldn’t start the import.")),
  });
  const submitUrl = (e: FormEvent) => {
    e.preventDefault();
    setProblem(null);
    if (!/^https:\/\/\S+$/i.test(url.trim())) return setProblem("Paste an https:// link.");
    create.mutate({ url: url.trim() });
  };
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="new-compilation">
        <DialogHeader>
          <DialogTitle>New compilation import</DialogTitle>
          <DialogDescription>Turn a long recording (an album in one file, a DJ mix, a concert or a video with several songs) into tracks.</DialogDescription>
        </DialogHeader>
        <FormField label="Name" optional hint="Defaults to the recording’s title.">
          {(c) => <Input {...c} value={name} onChange={(e) => setName(e.target.value)} maxLength={300} />}
        </FormField>
        <Tabs value={tab} onValueChange={setTab} className="gap-3">
          <TabsList>
            <TabsTrigger value="track">
              <Library aria-hidden /> A track in my library
            </TabsTrigger>
            <TabsTrigger value="link">
              <Link2 aria-hidden /> A link
            </TabsTrigger>
          </TabsList>
          <TabsContent value="track" className="grid gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <Input value={q} onChange={(e) => setQ(e.target.value)} className="pl-9" aria-label="Search your library" placeholder="Search your library" autoFocus />
            </div>
            <ul className="grid gap-1" data-testid="compilation-track-results">
              {(tracks.data?.tracks ?? [])
                .filter((t) => !t.segment)
                .map((t) => (
                  <li key={t.id}>
                    <Button variant="ghost" className="h-auto w-full justify-start py-1.5 text-left" disabled={create.isPending} onClick={() => create.mutate({ track_id: t.id })} aria-label={`Use ${t.title}`}>
                      <span className="min-w-0 flex-1 truncate">
                        {t.title} <span className="text-muted-foreground">— {t.artists.map((a) => a.name).join(", ")}</span>
                      </span>
                      <span className="shrink-0 font-mono text-xs text-muted-foreground">{formatTime(t.duration_ms)}</span>
                    </Button>
                  </li>
                ))}
            </ul>
            <p className="text-xs text-muted-foreground">Chapters in the file, or a .cue file next to it, are read straight away.</p>
          </TabsContent>
          <TabsContent value="link">
            <form className="grid gap-2" onSubmit={submitUrl}>
              <FormField label="Link" hint="An authorized source. Its chapters or description timestamps are read, and the audio is downloaded through your download settings.">
                {(c) => <Input {...c} type="url" inputMode="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" />}
              </FormField>
              <div>
                <Button type="submit" disabled={create.isPending || !url.trim()}>
                  Start
                </Button>
              </div>
            </form>
          </TabsContent>
        </Tabs>
        {problem && (
          <p role="alert" className="text-sm text-destructive">
            {problem}
          </p>
        )}
      </DialogContent>
    </Dialog>
  );
}

function DeleteDialog({ imp, onClose }: { imp: CompilationImport; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [removeVirtual, setRemoveVirtual] = useState(false);
  const remove = useMutation({
    mutationFn: () => compilationsApi.remove(imp.id, removeVirtual),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["compilations"] });
      toast.success("Import deleted.");
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t delete the import.")),
  });
  const virtual = imp.mode === "virtual" && (imp.report.created ?? 0) > 0;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="delete-compilation">
        <DialogHeader>
          <DialogTitle>Delete “{imp.name}”?</DialogTitle>
          <DialogDescription>Only the import record goes. Files and playlists it made stay.</DialogDescription>
        </DialogHeader>
        {virtual && (
          <div className="flex items-start gap-2">
            <Checkbox id="remove-virtual" checked={removeVirtual} onCheckedChange={(v) => setRemoveVirtual(v === true)} className="mt-0.5" />
            <Label htmlFor="remove-virtual" className="font-normal">
              Also remove its virtual tracks ({imp.report.created}); they own no file
            </Label>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={() => remove.mutate()} disabled={remove.isPending}>
            Delete import
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Compilation imports (`/compilations`). */
export function CompilationsPage() {
  const params = useSearchParams();
  const router = useRouter();
  const list = useQuery({
    queryKey: COMPILATIONS_KEY,
    queryFn: compilationsApi.list,
    refetchInterval: (q) => (q.state.data?.items.some((i) => i.status === "processing" || i.source.status === "downloading") ? 5000 : false),
  });
  const options = useCompilationOptions();
  const off = options.data?.enabled === false;
  const [adding, setAdding] = useState(params.get("new") === "1");
  const [deleting, setDeleting] = useState<CompilationImport | null>(null);
  const items = list.data?.items ?? [];
  const closeNew = () => {
    setAdding(false);
    if (params.get("new")) router.replace("/compilations", { scroll: false });
  };
  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid="compilations-page">
      <PageHeader
        title="Compilation imports"
        description="Long recordings turned into tracks: albums in one file, DJ mixes, soundtracks, concerts and videos with several songs."
        className="pb-0"
        actions={
          <Button onClick={() => setAdding(true)} disabled={off} aria-describedby={off ? "compilations-off" : undefined} data-testid="new-compilation-button">
            <Plus aria-hidden /> New
          </Button>
        }
      />
      {off && (
        <div id="compilations-off">
          <ImporterOff />
        </div>
      )}
      {list.isPending ? (
        <Skeleton className="h-40" />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the imports" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Library}
          title="No compilation imports yet"
          description="Start from a long track in your library or a link. Chapters, CUE sheets and timestamps are read for you; you can adjust every boundary."
          action={
            <Button onClick={() => setAdding(true)} disabled={off}>
              <Plus aria-hidden /> New import
            </Button>
          }
        />
      ) : (
        <ul className="grid gap-2" data-testid="compilations-list">
          {items.map((i) => (
            <li key={i.id} className="flex min-w-0 flex-wrap items-center gap-3 rounded-xl border bg-card p-3" data-testid="compilation-row">
              <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
                <Link href={`/compilations/${i.id}`} className="truncate font-medium hover:underline">
                  {i.name}
                </Link>
                <span className="text-xs text-muted-foreground">
                  {[`${i.chapters.length} chapter${i.chapters.length === 1 ? "" : "s"}`, i.source.duration_ms ? formatTime(i.source.duration_ms) : null, `created ${formatDateTime(i.created_at)}`].filter(Boolean).join(" · ")}
                </span>
              </div>
              <span className="flex flex-wrap items-center gap-1.5">
                <ToneBadge tone={i.status === "completed" ? "good" : i.status === "failed" ? "bad" : i.status === "processing" ? "warning" : "neutral"}>{STATUS_LABELS[i.status] ?? i.status}</ToneBadge>
                {i.mode && <ToneBadge tone="neutral">{i.mode === "virtual" ? "Virtual" : "Files"}</ToneBadge>}
                {i.source.status === "downloading" && <ToneBadge tone="warning">Downloading</ToneBadge>}
              </span>
              <Button size="icon-sm" variant="ghost" className="text-destructive" aria-label={`Delete ${i.name}`} disabled={i.status === "processing"} onClick={() => setDeleting(i)}>
                <Trash2 aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
      )}
      {adding && !off && <NewImportDialog onClose={closeNew} />}
      {deleting && <DeleteDialog imp={deleting} onClose={() => setDeleting(null)} />}
    </div>
  );
}
