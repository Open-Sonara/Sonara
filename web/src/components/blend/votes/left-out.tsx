"use client";

/**
 * Sonara Blend (Phase 42), W2: what is left out of a Blend (`GET /blends/{id}/exclusions`): your own (nobody else sees
 * them; they count from the next playlist) and the Blend's (everyone sees them; people with `configure` change them),
 * each with until when. Leaving out an artist, a genre, a language, a kind of version or explicit music starts here;
 * tracks and songs are left out from their rows in the playlist.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ListSkeleton } from "@/components/ui/states";
import { genresApi, searchApi, versionsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { retryBlends } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import type { BlendDetail } from "@/lib/blend/types";
import { EXCLUDE_KINDS, untilText, votesApi, voteKeys, type Exclusion, type ExclusionKind } from "@/lib/blend/votes";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { isClosed, PageSection, QueryProblem } from "../music/page-parts";
import { problemText, todayIso } from "../playlist/track-dialogs";

export function LeftOut({ blend }: { blend: BlendDetail }) {
  const queryClient = useQueryClient();
  const headingRef = useRef<HTMLSpanElement>(null);
  const [adding, setAdding] = useState(false);
  const list = useQuery({ queryKey: voteKeys.exclusions(blend.id), queryFn: () => votesApi.exclusions(blend.id), retry: retryBlends });
  const closed = isClosed(blend);
  const remove = useMutation({
    mutationFn: (row: Exclusion) => votesApi.removeExclusion(blend.id, row.id),
    onSuccess: (_, row) => {
      toast.success(`${row.label} isn’t left out anymore.`);
      // focus: the next row's button, else the one before, else the heading
      const buttons = [...document.querySelectorAll<HTMLElement>("[data-exclusion-remove]")];
      const at = buttons.findIndex((b) => b.dataset.exclusionRemove === row.id);
      const next = buttons[at + 1] ?? buttons[at - 1] ?? null;
      void queryClient.invalidateQueries({ queryKey: blendKeys.votes(blend.id) });
      if (row.for === "blend") void queryClient.invalidateQueries({ queryKey: blendKeys.tracks(blend.id) });
      setTimeout(() => requestAnimationFrame(() => (next?.isConnected ? next : headingRef.current)?.focus()), 0);
    },
    onError: (error) => toast.error(problemText(error, "Couldn’t take it back.")),
  });
  const canAdd = !closed && blend.access.vote;
  return (
    <PageSection
      title={
        <span ref={headingRef} tabIndex={-1} className="outline-none">
          Left out
        </span>
      }
      headingId="blend-left-out-heading"
      description="What doesn’t come into this Blend’s playlists. Your own stay with you; nobody else sees them."
      actions={
        canAdd && (
          <Button variant="outline" size="sm" onClick={() => setAdding(true)} data-testid="blend-leave-out">
            <Plus aria-hidden /> Leave something out
          </Button>
        )
      }
      testId="blend-left-out"
    >
      {list.isPending ? (
        <ListSkeleton rows={2} />
      ) : list.isError ? (
        <QueryProblem error={list.error} title="Couldn’t load what is left out" onRetry={() => void list.refetch()} />
      ) : (
        <div className="grid gap-5 md:grid-cols-2">
          <ExclusionList
            title="Just for you"
            rows={list.data.items.filter((r) => r.for === "me")}
            empty="You left nothing out. Leave out a track or a song from its row in the playlist, or something else here."
            canRemove={!closed && (blend.access.vote || blend.access.configure)}
            removing={remove.isPending}
            onRemove={(row) => remove.mutate(row)}
          />
          <ExclusionList
            title="For everyone in this Blend"
            rows={list.data.items.filter((r) => r.for === "blend")}
            empty="Nothing is left out for everyone."
            canRemove={!closed && list.data.can_configure}
            removing={remove.isPending}
            onRemove={(row) => remove.mutate(row)}
          />
          {list.data.hidden > 0 && (
            <p className="text-xs text-muted-foreground md:col-span-2">
              {list.data.hidden === 1 ? "1 thing left out is" : `${list.data.hidden.toLocaleString("en-US")} things left out are`} about music your library restrictions hide.
            </p>
          )}
        </div>
      )}
      {adding && <LeaveOutForm open={adding} onOpenChange={setAdding} blend={blend} canConfigure={list.data?.can_configure ?? false} />}
    </PageSection>
  );
}

function ExclusionList({ title, rows, empty, canRemove, removing, onRemove }: { title: string; rows: Exclusion[]; empty: string; canRemove: boolean; removing: boolean; onRemove: (row: Exclusion) => void }) {
  const id = useId();
  return (
    <div className="grid content-start gap-2">
      <h3 id={id} className="text-sm font-medium">
        {title}
      </h3>
      {rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">{empty}</p>
      ) : (
        <ul className="grid gap-1.5" aria-labelledby={id}>
          {rows.map((row) => (
            <li key={row.id} className="flex min-w-0 items-start justify-between gap-3 rounded-lg border px-3 py-2" data-testid="blend-exclusion">
              <div className="grid min-w-0 gap-0.5">
                <span className="text-sm font-medium break-words">{row.label}</span>
                <span className="text-xs text-muted-foreground">
                  {[row.kind_label, untilText(row.until), row.pending ? "Counts with the next playlist" : null].filter(Boolean).join(" · ")}
                </span>
              </div>
              {canRemove && (
                <Button variant="ghost" size="icon-sm" aria-label={`Take back: ${row.label}`} disabled={removing} onClick={() => onRemove(row)} {...{ "data-exclusion-remove": row.id }}>
                  <Trash2 aria-hidden />
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

type FormKind = (typeof EXCLUDE_KINDS)[number]["value"];

function LeaveOutForm({ open, onOpenChange, blend, canConfigure }: { open: boolean; onOpenChange: (open: boolean) => void; blend: BlendDetail; canConfigure: boolean }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">{open && <LeaveOutBody blend={blend} canConfigure={canConfigure} onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function LeaveOutBody({ blend, canConfigure, onDone }: { blend: BlendDetail; canConfigure: boolean; onDone: () => void }) {
  const ids = useId();
  const queryClient = useQueryClient();
  const [kind, setKind] = useState<FormKind>("artist");
  const [ref, setRef] = useState<{ id: string; label: string } | null>(null);
  const [language, setLanguage] = useState("");
  const [scope, setScope] = useState<"me" | "blend">("me");
  const [always, setAlways] = useState(true);
  const [until, setUntil] = useState("");
  const [error, setError] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => votesApi.exclude(blend.id, { kind: kind as ExclusionKind, ref: kind === "explicit" ? null : kind === "language" ? language.trim() : (ref?.id ?? null), for: scope, until: always ? null : until }),
    onSuccess: (row) => {
      toast.success(`Left out: ${row.label}. ${untilText(row.until)}.`, { description: row.pending ? "It counts with the next playlist." : undefined });
      void queryClient.invalidateQueries({ queryKey: blendKeys.votes(blend.id) });
      if (scope === "blend") void queryClient.invalidateQueries({ queryKey: blendKeys.tracks(blend.id) });
      onDone();
    },
    onError: (err) => setError(problemText(err, "Couldn’t leave it out.")),
  });
  return (
    <form
      className="grid gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        setError(null);
        if ((kind === "artist" || kind === "genre" || kind === "version_type") && !ref) return setError("Choose what to leave out.");
        if (kind === "language" && !language.trim()) return setError("Write a language code, such as en or ja.");
        if (!always && !until) return setError("Choose the last day, or choose “Always”.");
        save.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Leave something out</DialogTitle>
        <DialogDescription>It doesn’t come into this Blend’s playlists. Your own library stays as it is.</DialogDescription>
      </DialogHeader>
      <FormField label="What">
        {(control) => (
          <SelectField
            {...control}
            value={kind}
            onValueChange={(v) => {
              setKind(v);
              setRef(null);
            }}
            options={EXCLUDE_KINDS.map((k) => ({ value: k.value, label: k.label }))}
          />
        )}
      </FormField>
      {kind === "artist" && <ArtistPicker value={ref} onChange={setRef} />}
      {kind === "genre" && <GenrePicker value={ref} onChange={setRef} />}
      {kind === "version_type" && <VersionTypePicker value={ref} onChange={setRef} />}
      {kind === "language" && (
        <FormField label="Language code" hint="Two or three letters, such as en, ja or pt; zxx is music without words.">
          {(control) => <Input {...control} value={language} maxLength={12} onChange={(e) => setLanguage(e.target.value)} className="w-40" />}
        </FormField>
      )}
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">For whom</legend>
        <RadioGroup value={scope} onValueChange={(v) => setScope(v as "me" | "blend")}>
          <div className="flex items-center gap-2">
            <RadioGroupItem value="me" id={`${ids}-me`} />
            <Label htmlFor={`${ids}-me`} className="font-normal">
              Just for me (from the next playlist)
            </Label>
          </div>
          {canConfigure && (
            <div className="flex items-center gap-2">
              <RadioGroupItem value="blend" id={`${ids}-blend`} />
              <Label htmlFor={`${ids}-blend`} className="font-normal">
                For everyone in this Blend (at once)
              </Label>
            </div>
          )}
        </RadioGroup>
      </fieldset>
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">How long</legend>
        <RadioGroup value={always ? "always" : "until"} onValueChange={(v) => setAlways(v === "always")}>
          <div className="flex items-center gap-2">
            <RadioGroupItem value="always" id={`${ids}-always`} />
            <Label htmlFor={`${ids}-always`} className="font-normal">
              Always
            </Label>
          </div>
          <div className="flex items-center gap-2">
            <RadioGroupItem value="until" id={`${ids}-until`} />
            <Label htmlFor={`${ids}-until`} className="font-normal">
              Until a day
            </Label>
          </div>
        </RadioGroup>
        {!always && <FormField label="Last day it’s left out">{(control) => <Input {...control} type="date" min={todayIso()} value={until} onChange={(e) => setUntil(e.target.value)} className="w-fit" />}</FormField>}
      </fieldset>
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Leave it out"}
        </Button>
      </DialogFooter>
    </form>
  );
}

type Picked = { id: string; label: string } | null;

function ArtistPicker({ value, onChange }: { value: Picked; onChange: (value: Picked) => void }) {
  const ids = useId();
  const [text, setText] = useState("");
  const q = useDebouncedValue(text.trim(), 250);
  const results = useQuery({ queryKey: queryKeys.search(q), queryFn: ({ signal }) => searchApi.search(q, 10, signal), enabled: q.length > 0, placeholderData: keepPreviousData });
  const artists = results.data?.artists ?? [];
  return (
    <div className="grid gap-2">
      <FormField label="Artist">{(control) => <Input {...control} type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Search the library" />}</FormField>
      <div aria-live="polite" className="grid gap-1">
        {value && <p className="text-xs text-muted-foreground">Chosen: {value.label}</p>}
        {q && results.isSuccess && artists.length === 0 && <p className="text-sm text-muted-foreground">No artist matches “{q}”.</p>}
        {artists.length > 0 && (
          <RadioGroup value={value?.id ?? ""} onValueChange={(id) => onChange({ id, label: artists.find((a) => a.id === id)?.name ?? "" })} aria-label="Artists found">
            {artists.slice(0, 8).map((a, i) => (
              <div key={a.id} className="flex items-center gap-2">
                <RadioGroupItem value={a.id} id={`${ids}-${i}`} />
                <Label htmlFor={`${ids}-${i}`} className="font-normal">
                  {a.name}
                </Label>
              </div>
            ))}
          </RadioGroup>
        )}
      </div>
    </div>
  );
}

function GenrePicker({ value, onChange }: { value: Picked; onChange: (value: Picked) => void }) {
  const genres = useQuery({ queryKey: queryKeys.genres, queryFn: genresApi.list, staleTime: 5 * 60_000 });
  const items = [...(genres.data?.items ?? [])].sort((a, b) => a.name.localeCompare(b.name));
  return (
    <FormField label="Genre" error={genres.isError ? "Couldn’t load the genres." : null}>
      {(control) => (
        <SelectField
          {...control}
          value={value?.id ?? ""}
          onValueChange={(id) => onChange({ id, label: items.find((g) => g.id === id)?.name ?? "" })}
          options={items.map((g) => ({ value: g.id, label: g.name }))}
          placeholder={genres.isPending ? "Loading…" : "Choose a genre"}
        />
      )}
    </FormField>
  );
}

function VersionTypePicker({ value, onChange }: { value: Picked; onChange: (value: Picked) => void }) {
  const types = useQuery({ queryKey: ["version-types", "blend-left-out"], queryFn: versionsApi.types, staleTime: 5 * 60_000 });
  const items = types.data?.items ?? [];
  return (
    <FormField label="Kind of version" error={types.isError ? "Couldn’t load the kinds of version." : null}>
      {(control) => (
        <SelectField
          {...control}
          value={value?.id ?? ""}
          onValueChange={(id) => onChange({ id, label: items.find((t) => t.slug === id)?.name ?? "" })}
          options={items.map((t) => ({ value: t.slug, label: t.name }))}
          placeholder={types.isPending ? "Loading…" : "Choose a kind"}
        />
      )}
    </FormField>
  );
}
