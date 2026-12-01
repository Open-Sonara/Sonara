"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, GitCompare, Link2, ListPlus, Lock, Pencil, Play, RefreshCw, Search, Trash2, Unlock, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { searchApi, versionsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ApiTrack, Relationship, TrackVersions, VersionType } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { playTracks } from "@/lib/library/play";
import { isPlayable } from "@/lib/library/track-mapping";
import { cn } from "@/lib/utils";
import { formatDuration } from "@/lib/utils/format";
import { compareRows, confidenceText, CREDIT_ROLES, evidenceWords, orderedBadges, roleLabel, setSeparateVersions, similarityWords, sourceWords, typeName } from "@/lib/versions/versions";
import { useDialogStore } from "@/stores/dialog-store";
import { OriginalRecordingCard } from "@/components/discovery/original-card";
import { AvailabilityBadge } from "@/components/storage/availability-badge";
import { groupVersions } from "@/lib/versions/version-groups";
import { useOfflineStore } from "@/stores/offline-store";
import { usePlayerStore } from "@/stores/player-store";

export const versionsKey = (trackId: string) => ["versions", "track", trackId] as const;

export function useVersionTypes() {
  return useQuery({ queryKey: ["versions", "types"], queryFn: versionsApi.types, staleTime: 5 * 60_000 });
}

/** Small type badges, e.g. next to titles: confirmed solid, suggested outlined. */
export function TypeBadge({ slug, catalog, suggested = false }: { slug: string; catalog: VersionType[]; suggested?: boolean }) {
  return (
    <span className={cn("inline-flex items-center rounded-full px-2 py-px text-[0.7rem] font-medium", suggested ? "border border-dashed border-muted-foreground/60 text-muted-foreground" : "bg-brand/15 text-brand-text")}>
      {typeName(slug, catalog)}
      {suggested && <span className="ml-1 font-normal">(suggested)</span>}
    </span>
  );
}

function useRefresh(trackId: string) {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: versionsKey(trackId) });
    void queryClient.invalidateQueries({ queryKey: ["versions"] });
  };
}

function TrackLine({ track, right }: { track: ApiTrack; right?: React.ReactNode }) {
  return (
    <div className="flex min-w-0 items-center gap-3">
      <Artwork src={track.artwork_url} size={64} className="size-10" sizes="40px" />
      <div className="grid min-w-0 flex-1">
        <Link href={`/tracks/${track.id}`} className="truncate text-sm font-medium hover:underline">
          {track.title}
        </Link>
        <span className="truncate text-xs text-muted-foreground">{[track.artists.map((a) => a.name).join(", "), formatDuration(track.duration_ms / 1000)].filter(Boolean).join(" · ")}</span>
      </div>
      {right}
    </div>
  );
}

function RelationshipRow({ rel, track, label, trackId, canEdit }: { rel: Relationship; track: ApiTrack | null; label?: string; trackId: string; canEdit: boolean }) {
  const refresh = useRefresh(trackId);
  const act = useMutation({
    mutationFn: async (what: "confirmed" | "rejected" | "remove"): Promise<unknown> => (what === "remove" ? versionsApi.removeRelationship(rel.id) : versionsApi.setRelationship(rel.id, what)),
    onSuccess: refresh,
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change the link.")),
  });
  const words = evidenceWords(rel.evidence, rel.method);
  const measured = similarityWords(rel.similarity);
  return (
    <li className="grid min-w-0 gap-1.5 rounded-xl border bg-background/40 p-3" data-testid="version-relationship">
      {track ? (
        <TrackLine track={track} />
      ) : rel.composition ? (
        <Link href={`/compositions/${rel.composition.id}`} className="text-sm font-medium hover:underline">
          {rel.composition.title}
          {rel.composition.original_artist ? ` — ${rel.composition.original_artist}` : ""}
        </Link>
      ) : null}
      <p className="text-xs text-muted-foreground">
        {[label, rel.status === "suggested" ? "Suggested" : rel.status === "confirmed" ? "Confirmed" : "Rejected", confidenceText(rel.confidence), words.join(" · ")].filter(Boolean).join(" · ")}
      </p>
      {measured.length > 0 && (
        <ul className="grid gap-0.5 text-xs text-muted-foreground" aria-label="What Sonara measured" data-testid="relationship-measured">
          {measured.map((m) => (
            <li key={m}>{m}</li>
          ))}
        </ul>
      )}
      {canEdit && (
        <div className="flex flex-wrap gap-1">
          {rel.status === "suggested" && (
            <>
              <Button size="xs" variant="outline" onClick={() => act.mutate("confirmed")} disabled={act.isPending}>
                <Check aria-hidden /> Confirm
              </Button>
              <Button size="xs" variant="ghost" onClick={() => act.mutate("rejected")} disabled={act.isPending}>
                <X aria-hidden /> Reject
              </Button>
            </>
          )}
          {rel.status === "confirmed" && (
            <Button size="xs" variant="ghost" className="text-destructive" onClick={() => act.mutate(rel.origin === "user" ? "remove" : "rejected")} disabled={act.isPending}>
              <Trash2 aria-hidden /> {rel.origin === "user" ? "Remove link" : "Not related"}
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

function TypesDialog({ trackId, current, catalog, onClose }: { trackId: string; current: string[]; catalog: VersionType[]; onClose: () => void }) {
  const refresh = useRefresh(trackId);
  const [chosen, setChosen] = useState<string[]>(current);
  const save = useMutation({
    mutationFn: () => versionsApi.setTypes(trackId, chosen),
    onSuccess: () => {
      refresh();
      toast.success("Version types saved.");
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the types.")),
  });
  const offered = catalog.filter((t) => t.active !== false || current.includes(t.slug));
  const groups = [...new Set(offered.map((t) => t.category))];
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[88dvh] overflow-y-auto sm:max-w-lg" data-testid="version-types-dialog">
        <DialogHeader>
          <DialogTitle>Version types</DialogTitle>
          <DialogDescription>Exactly these are kept (confirmed); the others are rejected. None means an original recording.</DialogDescription>
        </DialogHeader>
        {groups.map((g) => (
          <fieldset key={g} className="grid gap-1.5">
            <legend className="mb-1 text-xs font-semibold tracking-wide text-muted-foreground uppercase">{g}</legend>
            <div className="grid gap-1.5 sm:grid-cols-2">
              {offered
                .filter((t) => t.category === g)
                .map((t) => (
                  <div key={t.slug} className="flex items-center gap-2">
                    <Checkbox id={`vt-${t.slug}`} checked={chosen.includes(t.slug)} onCheckedChange={(v) => setChosen((c) => (v === true ? [...c, t.slug] : c.filter((x) => x !== t.slug)))} />
                    <Label htmlFor={`vt-${t.slug}`} className="font-normal">
                      {t.name}
                    </Label>
                  </div>
                ))}
            </div>
          </fieldset>
        ))}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending}>
            Save types
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function CreditsDialog({ trackId, versions, onClose }: { trackId: string; versions: TrackVersions; onClose: () => void }) {
  const refresh = useRefresh(trackId);
  const [rows, setRows] = useState(versions.credits.map((c) => ({ name: c.name, role: c.role, artist_id: c.artist_id })));
  const save = useMutation({
    mutationFn: () => versionsApi.setCredits(trackId, rows.filter((r) => r.name.trim()).map((r) => ({ ...r, name: r.name.trim() }))),
    onSuccess: () => {
      refresh();
      toast.success("Credits saved and locked against detection.");
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the credits.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[88dvh] overflow-y-auto sm:max-w-lg" data-testid="credits-dialog">
        <DialogHeader>
          <DialogTitle>Credits</DialogTitle>
          <DialogDescription>
            Saving locks the credits so detection won’t change them. Uploaders and source channels have roles of their own and aren’t made a download’s performer (an
            artist’s own “- Topic” or VEVO channel names the artist).
          </DialogDescription>
        </DialogHeader>
        <ul className="grid gap-2">
          {rows.map((r, i) => (
            <li key={i} className="flex flex-wrap items-end gap-2">
              <FormField label="Role" className="w-40">
                {(control) => <SelectField {...control} value={r.role} onValueChange={(v) => setRows((x) => x.map((y, j) => (j === i ? { ...y, role: v } : y)))} options={CREDIT_ROLES} />}
              </FormField>
              <FormField label="Name" className="min-w-40 flex-1">
                {(control) => <Input {...control} value={r.name} onChange={(e) => setRows((x) => x.map((y, j) => (j === i ? { ...y, name: e.target.value } : y)))} maxLength={200} />}
              </FormField>
              <Button size="icon-sm" variant="ghost" aria-label={`Remove credit ${r.name || i + 1}`} onClick={() => setRows((x) => x.filter((_, j) => j !== i))}>
                <X aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
        <div>
          <Button size="sm" variant="outline" onClick={() => setRows((x) => [...x, { name: "", role: "performer", artist_id: null }])}>
            Add credit
          </Button>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending}>
            Save credits
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function LinkDialog({ trackId, title, mode, onClose }: { trackId: string; title: string; mode: "composition" | "derived"; onClose: () => void }) {
  const refresh = useRefresh(trackId);
  const [q, setQ] = useState(mode === "composition" ? title : "");
  const [debounced, setDebounced] = useState(q);
  const [problem, setProblem] = useState<string | null>(null);
  const [newTitle, setNewTitle] = useState(title);
  const [newArtist, setNewArtist] = useState("");
  useEffect(() => {
    const t = window.setTimeout(() => setDebounced(q.trim()), 300);
    return () => window.clearTimeout(t);
  }, [q]);
  const compositions = useQuery({ queryKey: ["versions", "compositions", debounced], queryFn: () => versionsApi.compositions({ q: debounced, limit: 10 }), enabled: mode === "composition" && debounced.length > 0 });
  const tracks = useQuery({ queryKey: ["search", "derived", debounced], queryFn: ({ signal }) => searchApi.search(debounced, 10, signal), enabled: mode === "derived" && debounced.length >= 2 });
  const link = useMutation({
    mutationFn: (body: Parameters<typeof versionsApi.link>[1]) => versionsApi.link(trackId, body),
    onSuccess: () => {
      refresh();
      toast.success("Linked.");
      onClose();
    },
    onError: (error) => setProblem(isApiError(error) && Object.values(error.fieldErrors)[0] ? Object.values(error.fieldErrors)[0]! : errorMessage(error, "Couldn’t link that.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[88dvh] overflow-y-auto sm:max-w-lg" data-testid="version-link-dialog">
        <DialogHeader>
          <DialogTitle>{mode === "composition" ? "Link to a composition" : "Derived from…"}</DialogTitle>
          <DialogDescription>{mode === "composition" ? "The song this recording performs." : "The recording this one was made from (a nightcore, remix, edit…)."}</DialogDescription>
        </DialogHeader>
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input value={q} onChange={(e) => setQ(e.target.value)} className="pl-9" aria-label={mode === "composition" ? "Search compositions" : "Search tracks"} placeholder="Search" />
        </div>
        {problem && (
          <p role="alert" className="text-sm text-destructive">
            {problem}
          </p>
        )}
        <ul className="grid gap-1">
          {mode === "composition"
            ? (compositions.data?.items ?? []).map((c) => (
                <li key={c.id}>
                  <Button variant="ghost" className="h-auto w-full justify-start py-2 text-left" onClick={() => link.mutate({ kind: "recording_of", composition_id: c.id })}>
                    <Link2 aria-hidden /> {c.title}
                    {c.original_artist ? ` — ${c.original_artist}` : ""}
                  </Button>
                </li>
              ))
            : (tracks.data?.tracks ?? [])
                .filter((t) => t.id !== trackId)
                .map((t) => (
                  <li key={t.id}>
                    <Button variant="ghost" className="h-auto w-full justify-start py-2 text-left" onClick={() => link.mutate({ kind: "derived_from", related_track_id: t.id })} aria-label={`Derived from ${t.title}`}>
                      <Link2 aria-hidden /> {t.title} — {t.artists.map((a) => a.name).join(", ")}
                    </Button>
                  </li>
                ))}
        </ul>
        {mode === "composition" && (
          <form
            className="grid gap-2 rounded-xl border bg-background/40 p-3"
            onSubmit={(e) => {
              e.preventDefault();
              if (newTitle.trim()) link.mutate({ kind: "recording_of", new_composition: { title: newTitle.trim(), original_artist: newArtist.trim() || undefined } });
            }}
          >
            <p className="text-sm font-medium">Or create a new composition</p>
            <FormField label="Title">{(control) => <Input {...control} value={newTitle} onChange={(e) => setNewTitle(e.target.value)} maxLength={300} />}</FormField>
            <FormField label="Original artist" optional>
              {(control) => <Input {...control} value={newArtist} onChange={(e) => setNewArtist(e.target.value)} maxLength={300} />}
            </FormField>
            <div>
              <Button type="submit" size="sm" variant="outline" disabled={!newTitle.trim() || link.isPending}>
                Create and link
              </Button>
            </div>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

function SourceDialog({ trackId, versions, onClose }: { trackId: string; versions: TrackVersions; onClose: () => void }) {
  const refresh = useRefresh(trackId);
  const [title, setTitle] = useState(versions.source_title ?? "");
  const [description, setDescription] = useState(versions.source_description ?? "");
  const save = useMutation({
    mutationFn: () => versionsApi.setSource(trackId, { source_title: title.trim() || null, source_description: description.trim() || null }),
    onSuccess: () => {
      refresh();
      toast.success("Source saved. Versions are detected again.");
      onClose();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the source.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[88dvh] overflow-y-auto sm:max-w-lg" data-testid="source-dialog">
        <DialogHeader>
          <DialogTitle>Where it came from</DialogTitle>
          <DialogDescription>The title and description where this file came from, such as a video. Detection reads them again; the track’s title doesn’t change.</DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <FormField label="Source title" optional>
            {(control) => <Input {...control} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={500} />}
          </FormField>
          <FormField label="Source description" optional hint="Up to 2,000 characters.">
            {(control) => <Textarea {...control} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={2000} rows={5} />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={save.isPending}>
              Save source
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function GenreSuggestions({ trackId, versions, canEdit }: { trackId: string; versions: TrackVersions; canEdit: boolean }) {
  const refresh = useRefresh(trackId);
  const queryClient = useQueryClient();
  const decide = useMutation({
    mutationFn: ({ id, status }: { id: string; status: "accepted" | "dismissed" }) => versionsApi.decideGenre(trackId, id, status),
    onSuccess: (_, v) => {
      refresh();
      void queryClient.invalidateQueries({ queryKey: ["tracks"] });
      toast.success(v.status === "accepted" ? "Genre added." : "Suggestion dismissed.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
  });
  const items = versions.genre_suggestions ?? [];
  if (items.length === 0) return null;
  return (
    <section aria-labelledby="genre-suggestions-title" className="grid gap-2 rounded-xl border border-dashed bg-background/40 p-3" data-testid="genre-suggestions">
      <h2 id="genre-suggestions-title" className="text-sm font-medium">
        Genres to check
      </h2>
      <p className="text-xs text-muted-foreground">Suggested from this recording’s versions. They’re not added until you accept them.</p>
      <ul className="grid gap-1.5">
        {items.map((g) => (
          <li key={g.id} className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
            <span className="font-medium">{g.name}</span>
            <span className="min-w-0 flex-1 text-xs text-muted-foreground">{g.evidence}</span>
            {canEdit && (
              <span className="flex gap-1">
                <Button size="xs" variant="outline" onClick={() => decide.mutate({ id: g.id, status: "accepted" })} disabled={decide.isPending} aria-label={`Add ${g.name} to the genres`}>
                  <Check aria-hidden /> Add
                </Button>
                <Button size="xs" variant="ghost" onClick={() => decide.mutate({ id: g.id, status: "dismissed" })} disabled={decide.isPending} aria-label={`Dismiss ${g.name}`}>
                  <X aria-hidden /> Dismiss
                </Button>
              </span>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Two versions side by side, with A/B switching at the same position. */
function CompareDialog({ a, b, catalog, onClose }: { a: ApiTrack; b: ApiTrack; catalog: VersionType[]; onClose: () => void }) {
  const current = usePlayerStore((s) => s.queue[s.index]?.track.id);
  const measured = useQuery({ queryKey: ["versions", "compare", a.id, b.id], queryFn: () => versionsApi.compare(a.id, b.id) });
  const lines = similarityWords(measured.data?.similarity);
  const links = (measured.data?.relationships ?? []).map((r) => ({ id: r.id, text: [r.track_id === a.id ? "A is made from B" : "B is made from A", r.status === "confirmed" ? "confirmed" : "suggested", ...evidenceWords(r.evidence, r.method)].join(" · ") }));
  const swap = (target: ApiTrack) => {
    const pos = usePlayerStore.getState().currentTime;
    if (!playTracks([target], 0)) return;
    window.setTimeout(() => usePlayerStore.getState().seek(pos), 400);
  };
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[88dvh] overflow-y-auto sm:max-w-2xl" data-testid="compare-dialog">
        <DialogHeader>
          <DialogTitle>Compare versions</DialogTitle>
          <DialogDescription>Switching keeps your position, so you can hear the difference.</DialogDescription>
        </DialogHeader>
        <div className="min-w-0 overflow-x-auto rounded-xl border [contain:paint]" role="region" aria-label="Comparison" tabIndex={0}>
          <table className="w-full min-w-[28rem] text-sm">
            <thead className="bg-muted/50 text-left text-xs">
              <tr>
                <th scope="col" className="px-3 py-2 font-medium" />
                <th scope="col" className="px-3 py-2 font-medium">
                  A · {a.title}
                </th>
                <th scope="col" className="px-3 py-2 font-medium">
                  B · {b.title}
                </th>
              </tr>
            </thead>
            <tbody>
              {compareRows(a, b, catalog).map((r) => (
                <tr key={r.label} className={cn("border-t", r.differs && "bg-brand/5")}>
                  <th scope="row" className="px-3 py-2 text-left font-medium text-muted-foreground">
                    {r.label}
                  </th>
                  <td className="px-3 py-2">{r.a}</td>
                  <td className="px-3 py-2">{r.b}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <section aria-labelledby="compare-measured-title" className="grid gap-1.5" data-testid="compare-measured">
          <h3 id="compare-measured-title" className="text-sm font-medium">
            What Sonara measured
          </h3>
          {measured.isPending ? (
            <Skeleton className="h-10" />
          ) : measured.isError ? (
            <p className="text-sm text-muted-foreground">Couldn’t load the measurements.</p>
          ) : lines.length === 0 && links.length === 0 ? (
            <p className="text-sm text-muted-foreground">Nothing measured between these two yet. Sonara compares recordings by sound when it detects versions in the background.</p>
          ) : (
            <ul className="grid gap-1 text-sm">
              {lines.map((line) => (
                <li key={line}>{line}</li>
              ))}
              {links.map((link) => (
                <li key={link.id}>{link.text}</li>
              ))}
            </ul>
          )}
        </section>
        <DialogFooter className="flex-wrap">
          <Button variant={current === a.id ? "default" : "outline"} onClick={() => swap(a)} disabled={!isPlayable(a)}>
            <Play aria-hidden /> Play A
          </Button>
          <Button variant={current === b.id ? "default" : "outline"} onClick={() => swap(b)} disabled={!isPlayable(b)}>
            <Play aria-hidden /> Play B
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** "Other Versions": the original, every other version, derivations, credits and (for editors) the tools. */
export function TrackVersionsPanel({ trackId, title, track }: { trackId: string; title: string; track?: ApiTrack }) {
  const user = useCurrentUser();
  const canEdit = hasPermission(user, "metadata.edit");
  const openDialog = useDialogStore((s) => s.open);
  const catalog = useVersionTypes().data?.items ?? [];
  const versions = useQuery({ queryKey: versionsKey(trackId), queryFn: () => versionsApi.forTrack(trackId) });
  const refresh = useRefresh(trackId);
  const [dialog, setDialog] = useState<"types" | "credits" | "composition" | "derived" | "source" | null>(null);
  const [picked, setPicked] = useState<string[]>([]);
  const [comparing, setComparing] = useState<[ApiTrack, ApiTrack] | null>(null);
  const offline = useOfflineStore((s) => s.sizes);
  const detect = useMutation({
    mutationFn: () => versionsApi.detect(trackId),
    onSuccess: () => {
      refresh();
      toast.success("Detected again.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t detect versions.")),
  });
  const decideType = useMutation({
    mutationFn: ({ slug, status }: { slug: string; status: "confirmed" | "rejected" }) => versionsApi.reviewType(trackId, slug, status),
    onSuccess: refresh,
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
  });
  const unlock = useMutation({ mutationFn: () => versionsApi.unlockCredits(trackId), onSuccess: refresh, onError: (error) => toast.error(errorMessage(error, "Couldn’t unlock the credits.")) });
  if (versions.isPending) return <Skeleton className="h-48" />;
  if (versions.isError) return <ErrorState error={versions.error} title="Couldn’t load the versions" onRetry={() => void versions.refetch()} />;
  const v = versions.data;
  const badges = orderedBadges(v.types, catalog);
  const others = v.other_versions;
  const pickedTracks = picked.map((id) => others.find((o) => o.track.id === id)?.track).filter((t): t is ApiTrack => Boolean(t));
  return (
    <div className="grid min-w-0 gap-6" data-testid="track-versions">
      <section aria-label="Version types" className="grid gap-2">
        <div className="flex flex-wrap items-center gap-1.5" data-testid="version-badges">
          {badges.length === 0 ? (
            <span className="text-sm text-muted-foreground">An original recording (no version type).</span>
          ) : (
            badges.map((b) => (
              <span key={b.slug} className="inline-flex items-center gap-1">
                <TypeBadge slug={b.slug} catalog={catalog} suggested={b.status === "suggested"} />
                {canEdit && b.status === "suggested" && (
                  <>
                    <Button size="icon-xs" variant="ghost" aria-label={`Confirm ${typeName(b.slug, catalog)}`} onClick={() => decideType.mutate({ slug: b.slug, status: "confirmed" })}>
                      <Check aria-hidden />
                    </Button>
                    <Button size="icon-xs" variant="ghost" aria-label={`Reject ${typeName(b.slug, catalog)}`} onClick={() => decideType.mutate({ slug: b.slug, status: "rejected" })}>
                      <X aria-hidden />
                    </Button>
                  </>
                )}
              </span>
            ))
          )}
        </div>
        {canEdit && (
          <div className="flex flex-wrap gap-1.5">
            <Button size="sm" variant="outline" onClick={() => setDialog("types")}>
              Edit version types
            </Button>
            <Button size="sm" variant="outline" onClick={() => setDialog("composition")}>
              Link to composition…
            </Button>
            <Button size="sm" variant="outline" onClick={() => setDialog("derived")}>
              Derived from…
            </Button>
            <Button size="sm" variant="ghost" onClick={() => detect.mutate()} disabled={detect.isPending}>
              <RefreshCw aria-hidden /> Detect again
            </Button>
          </div>
        )}
        {badges.some((b) => (b.sources ?? []).length > 0) && (
          <details className="text-xs text-muted-foreground" data-testid="version-sources">
            <summary className="cursor-pointer rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring">How these were found</summary>
            <ul className="mt-1.5 grid gap-1">
              {badges
                .filter((b) => (b.sources ?? []).length > 0)
                .map((b) => (
                  <li key={b.slug}>
                    <span className="font-medium text-foreground">{typeName(b.slug, catalog)}:</span> {sourceWords(b.sources).join("; ")}
                  </li>
                ))}
            </ul>
          </details>
        )}
      </section>

      {(v.source_title || v.source_description || canEdit) && (
        <section aria-labelledby="source-title-heading" className="grid gap-1.5" data-testid="version-source">
          <div className="flex flex-wrap items-center gap-2">
            <h2 id="source-title-heading" className="text-base font-semibold">
              Where it came from
            </h2>
            {canEdit && (
              <Button size="sm" variant="ghost" className="ml-auto" onClick={() => setDialog("source")}>
                <Pencil aria-hidden /> Edit
              </Button>
            )}
          </div>
          {v.source_title ? <p className="text-sm break-words">{v.source_title}</p> : <p className="text-sm text-muted-foreground">No source title (the file’s own title is used).</p>}
          {v.source_description && (
            <details className="text-xs text-muted-foreground">
              <summary className="cursor-pointer rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring">Source description</summary>
              <p className="mt-1 whitespace-pre-line break-words">{v.source_description}</p>
            </details>
          )}
        </section>
      )}

      <GenreSuggestions trackId={trackId} versions={v} canEdit={canEdit} />

      <section aria-labelledby="original-title" className="grid gap-2">
        <h2 id="original-title" className="text-base font-semibold">
          Original recording
        </h2>
        {v.original.track ? (
          <div className="rounded-xl border bg-card p-3" data-testid="original-card">
            <TrackLine track={v.original.track} />
          </div>
        ) : track ? (
          <OriginalRecordingCard track={track} versionType={badges.find((x) => x.status === "confirmed") ? typeName(badges.find((x) => x.status === "confirmed")!.slug, catalog) : null} fallback={<p className="text-sm text-muted-foreground">This is the original, or no original is known.</p>} />
        ) : (
          <p className="text-sm text-muted-foreground">This is the original, or no original is known.</p>
        )}
      </section>

      <section aria-labelledby="other-versions-title" className="grid gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 id="other-versions-title" className="text-base font-semibold">
            Other versions{others.length > 0 ? ` (${others.length})` : ""}
          </h2>
          {others.length >= 2 && (
            <Button size="sm" variant="outline" className="ml-auto" disabled={pickedTracks.length !== 2} onClick={() => setComparing([pickedTracks[0], pickedTracks[1]])} data-testid="compare-versions">
              <GitCompare aria-hidden /> Compare{pickedTracks.length > 0 ? ` (${pickedTracks.length}/2)` : ""}
            </Button>
          )}
        </div>
        {others.length === 0 ? (
          <p className="text-sm text-muted-foreground">No other versions of this song in your library.</p>
        ) : (
          <div className="grid gap-4" data-testid="other-versions">
            {groupVersions(others, catalog).map((group) => (
              <section key={group.key} aria-labelledby={`versions-${group.key}`} className="grid gap-2" data-testid="version-group" data-group={group.key}>
                <h3 id={`versions-${group.key}`} className="text-sm font-medium text-muted-foreground">
                  {group.label} ({group.items.length})
                </h3>
                <ul className="grid gap-2">
                  {group.items.map((o) => (
                    <li key={o.track.id} className="grid min-w-0 gap-1.5 rounded-xl border bg-card p-3" data-testid="other-version">
                      <div className="flex min-w-0 items-center gap-2">
                        {others.length >= 2 && (
                          <Checkbox
                            checked={picked.includes(o.track.id)}
                            onCheckedChange={(c) => setPicked((p) => (c === true ? [...p, o.track.id].slice(-2) : p.filter((x) => x !== o.track.id)))}
                            aria-label={`Pick ${o.track.title} to compare`}
                          />
                        )}
                        <div className="min-w-0 flex-1">
                          <TrackLine
                            track={o.track}
                            right={
                              <span className="flex shrink-0 gap-0.5">
                                <Button size="icon-sm" variant="ghost" aria-label={`Play ${o.track.title}`} disabled={!isPlayable(o.track)} onClick={() => playTracks([o.track])}>
                                  <Play aria-hidden />
                                </Button>
                                {track && (
                                  <Button size="icon-sm" variant="ghost" aria-label={`Compare ${o.track.title} with this recording`} onClick={() => setComparing([track, o.track])}>
                                    <GitCompare aria-hidden />
                                  </Button>
                                )}
                                <Button size="icon-sm" variant="ghost" aria-label={`Add ${o.track.title} to a playlist`} onClick={() => openDialog({ kind: "add-to-playlist", payload: { track_ids: [o.track.id] }, label: o.track.title })}>
                                  <ListPlus aria-hidden />
                                </Button>
                              </span>
                            }
                          />
                        </div>
                      </div>
                      <div className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
                        {o.relation === "original" && <span className="rounded-full border px-2 py-px">Original</span>}
                        {o.types.map((s) => (
                          <TypeBadge key={s} slug={s} catalog={catalog} />
                        ))}
                        <span>{o.status === "suggested" ? `Suggested${o.confidence ? ` · ${Math.round(o.confidence * 100)}%` : ""}` : "Confirmed"}</span>
                        {(o.track.genres ?? []).length > 0 && <span>· {(o.track.genres ?? []).map((g) => g.name).join(", ")}</span>}
                        <span>· In your library</span>
                        {offline.has(o.track.id) && <span>· Saved for offline</span>}
                        {!isPlayable(o.track) && <span>· not playable here</span>}
                        <AvailabilityBadge availability={o.track.availability} />
                      </div>
                      {similarityWords(o.similarity).length > 0 && <p className="text-xs text-muted-foreground">{similarityWords(o.similarity).join(" · ")}</p>}
                    </li>
                  ))}
                </ul>
              </section>
            ))}
          </div>
        )}
      </section>

      {(v.compositions.length > 0 || v.derived_from.length > 0 || v.derivatives.length > 0) && (
        <section aria-labelledby="links-title" className="grid gap-3">
          <h2 id="links-title" className="text-base font-semibold">
            Links
          </h2>
          {v.compositions.length > 0 && (
            <ul className="grid gap-2" aria-label="Compositions">
              {v.compositions.map((r) => (
                <RelationshipRow key={r.id} rel={r} track={null} label="Performs" trackId={trackId} canEdit={canEdit} />
              ))}
            </ul>
          )}
          {v.derived_from.length > 0 && (
            <ul className="grid gap-2" aria-label="Derived from">
              {v.derived_from.map((d) => (
                <RelationshipRow key={d.relationship.id} rel={d.relationship} track={d.track} label="Derived from" trackId={trackId} canEdit={canEdit} />
              ))}
            </ul>
          )}
          {v.derivatives.length > 0 && (
            <ul className="grid gap-2" aria-label="Derivatives">
              {v.derivatives.map((d) => (
                <RelationshipRow key={d.relationship.id} rel={d.relationship} track={d.track} label="Made from this" trackId={trackId} canEdit={canEdit} />
              ))}
            </ul>
          )}
        </section>
      )}

      <section aria-labelledby="credits-title" className="grid gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 id="credits-title" className="text-base font-semibold">
            Credits
          </h2>
          {v.credits_locked && (
            <span className="flex items-center gap-1 text-xs text-muted-foreground" data-testid="credits-locked">
              <Lock className="size-3.5" aria-hidden /> Locked
            </span>
          )}
          {canEdit && (
            <span className="ml-auto flex gap-1">
              {v.credits_locked && (
                <Button size="sm" variant="ghost" onClick={() => unlock.mutate()} disabled={unlock.isPending}>
                  <Unlock aria-hidden /> Unlock
                </Button>
              )}
              <Button size="sm" variant="outline" onClick={() => setDialog("credits")}>
                Edit credits
              </Button>
            </span>
          )}
        </div>
        {v.credits.length === 0 ? (
          <p className="text-sm text-muted-foreground">No credits beyond the artists.</p>
        ) : (
          <ul className="flex flex-wrap gap-1.5" data-testid="credits">
            {v.credits.map((c) => (
              <li key={c.id} className="rounded-full border px-2.5 py-0.5 text-xs">
                <span className="text-muted-foreground">{roleLabel(c.role)}:</span>{" "}
                {c.artist_id ? (
                  <Link href={`/artists/${c.artist_id}`} className="hover:underline">
                    {c.name}
                  </Link>
                ) : (
                  c.name
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {dialog === "types" && <TypesDialog trackId={trackId} current={v.types.filter((t) => t.status === "confirmed").map((t) => t.slug)} catalog={catalog} onClose={() => setDialog(null)} />}
      {dialog === "credits" && <CreditsDialog trackId={trackId} versions={v} onClose={() => setDialog(null)} />}
      {dialog === "source" && <SourceDialog trackId={trackId} versions={v} onClose={() => setDialog(null)} />}
      {(dialog === "composition" || dialog === "derived") && <LinkDialog trackId={trackId} title={title} mode={dialog === "composition" ? "composition" : "derived"} onClose={() => setDialog(null)} />}
      {comparing && <CompareDialog a={comparing[0]} b={comparing[1]} catalog={catalog} onClose={() => setComparing(null)} />}
    </div>
  );
}

/** Loads the version preferences once, so the player's shuffle can keep versions apart. */
export function VersionsBridge() {
  const user = useCurrentUser();
  const prefs = useQuery({ queryKey: ["me", "version-preferences"], queryFn: versionsApi.preferences, enabled: hasPermission(user, "library.stream"), staleTime: 5 * 60_000 });
  useEffect(() => {
    setSeparateVersions(Boolean(prefs.data?.separate_versions));
  }, [prefs.data?.separate_versions]);
  return null;
}

/** A small chip in track lists naming what kind of version a recording is (names come from the cached catalog, never a request). */
export function ListVersionBadge({ types }: { types?: string[] | null }) {
  const queryClient = useQueryClient();
  const names = (types ?? []).filter((s) => s !== "original");
  if (names.length === 0) return null;
  const catalog = queryClient.getQueryData<{ items: VersionType[] }>(["versions", "types"])?.items;
  const labels = names.map((s) => typeName(s, catalog));
  return (
    <span className="max-w-28 shrink-0 truncate rounded-sm border px-1 text-[0.6rem] font-medium text-muted-foreground" title={labels.join(", ")} data-testid="list-version-badge">
      {labels[0]}
      {labels.length > 1 ? ` +${labels.length - 1}` : ""}
    </span>
  );
}
