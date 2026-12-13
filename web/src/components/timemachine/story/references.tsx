"use client";

/**
 * Sonara Time Machine (Phase 41), W3: what a memory or life chapter refers to. `ReferencesField` edits the list in a
 * form (recordings, albums and artists from search, your playlists, listening eras, life chapters, and dates);
 * `ReferencesView` shows a saved list: recordings as a list that plays, the rest as links where there's a page, each
 * with its status ("No longer in your library", "Something you can't access now"). Saved names keep deleted things
 * readable.
 */
import { useQuery } from "@tanstack/react-query";
import { Plus, Search, X } from "lucide-react";
import Link from "next/link";
import { useId, useState } from "react";
import { ItemActions } from "@/components/timemachine/shared/item-actions";
import { ItemList } from "@/components/timemachine/shared/item-list";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ToneBadge } from "@/components/ui/tone-badge";
import { playlistsApi, searchApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { approxError, approxLabel, rangeError } from "@/lib/timemachine/approx";
import { chapterKeys, chaptersApi } from "@/lib/timemachine/chapters";
import { eraKeys, erasApi, eraSpan } from "@/lib/timemachine/eras";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { MAX_REFERENCES, REFERENCE_KIND_LABELS, referenceDetail, referenceHref, referenceIdentity, type DraftReference, type Reference } from "@/lib/timemachine/references";
import type { TimeMachineItem } from "@/lib/timemachine/types";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { ApproxDateField } from "./form-parts";

type AddKind = "music" | "playlist" | "era" | "chapter" | "range";

const ADD_KINDS: { value: AddKind; label: string }[] = [
  { value: "music", label: "Music" },
  { value: "playlist", label: "A playlist" },
  { value: "era", label: "A listening era" },
  { value: "chapter", label: "A life chapter" },
  { value: "range", label: "Dates" },
];

function AddMusic({ onAdd }: { onAdd: (d: DraftReference) => void }) {
  const id = useId();
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const found = useQuery({ queryKey: ["timemachine", "ref-search", q], queryFn: ({ signal }) => searchApi.search(q, 6, signal), enabled: q.length > 1, staleTime: 30_000 });
  const rows: DraftReference[] = found.data
    ? [
        ...found.data.tracks.map((t) => ({ input: { kind: "track" as const, id: t.id }, label: t.title, subtitle: t.artists.map((a) => a.name).join(", ") || null, status: null, keepable: true })),
        ...found.data.albums.map((a) => ({ input: { kind: "album" as const, id: a.id }, label: a.title, subtitle: a.artist?.name ?? null, status: null, keepable: true })),
        ...found.data.artists.map((a) => ({ input: { kind: "artist" as const, id: a.id }, label: a.name, subtitle: null, status: null, keepable: true })),
      ]
    : [];
  return (
    <div className="grid gap-2">
      <Label htmlFor={id}>Search your library</Label>
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input id={id} value={query} onChange={(e) => setQuery(e.target.value)} className="pl-8" autoComplete="off" placeholder="A song, album or artist" data-testid="timemachine-ref-search" />
      </div>
      {q.length > 1 && (
        <ul className="grid max-h-64 gap-0.5 overflow-y-auto" aria-label="Found in your library">
          {found.isPending ? (
            <li className="px-1 text-sm text-muted-foreground">Searching…</li>
          ) : found.isError ? (
            <li className="px-1 text-sm text-destructive">{errorMessage(found.error, "Couldn’t search.")}</li>
          ) : rows.length === 0 ? (
            <li className="px-1 text-sm text-muted-foreground">Nothing matches.</li>
          ) : (
            rows.map((r) => (
              <li key={referenceIdentity(r.input)}>
                <button
                  type="button"
                  className="flex min-h-11 w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                  onClick={() => {
                    onAdd(r);
                    setQuery("");
                  }}
                  data-testid="timemachine-ref-result"
                >
                  <Plus className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                  <span className="grid min-w-0">
                    <span className="truncate font-medium">{r.label}</span>
                    <span className="truncate text-xs text-muted-foreground">{[REFERENCE_KIND_LABELS[r.input.kind], r.subtitle].filter(Boolean).join(" · ")}</span>
                  </span>
                </button>
              </li>
            ))
          )}
        </ul>
      )}
    </div>
  );
}

function AddFromList({ kind, onAdd, excludeChapter }: { kind: "playlist" | "era" | "chapter"; onAdd: (d: DraftReference) => void; excludeChapter?: string | null }) {
  const [chosen, setChosen] = useState("");
  const playlists = useQuery({ queryKey: queryKeys.playlists, queryFn: playlistsApi.list, enabled: kind === "playlist" });
  const eras = useQuery({ queryKey: eraKeys.list(["accepted", "proposed"]), queryFn: () => erasApi.list(["accepted", "proposed"]), enabled: kind === "era" });
  const chapters = useQuery({ queryKey: chapterKeys.list(null), queryFn: () => chaptersApi.list(), enabled: kind === "chapter" });
  const options: { value: string; label: string; subtitle: string | null }[] =
    kind === "playlist"
      ? (playlists.data?.playlists ?? []).map((p) => ({ value: p.id, label: p.name, subtitle: null }))
      : kind === "era"
        ? (eras.data?.items ?? []).map((e) => ({ value: e.id, label: e.title, subtitle: eraSpan(e) }))
        : (chapters.data?.items ?? []).filter((c) => c.id !== excludeChapter).map((c) => ({ value: c.id, label: c.title, subtitle: c.label }));
  const loading = kind === "playlist" ? playlists.isPending : kind === "era" ? eras.isPending : chapters.isPending;
  const picked = options.find((o) => o.value === chosen) ?? null;
  const what = kind === "playlist" ? "playlist" : kind === "era" ? "listening era" : "life chapter";
  if (!loading && options.length === 0) return <p className="text-sm text-muted-foreground">You have no {what}s to refer to yet.</p>;
  return (
    <div className="flex flex-wrap items-end gap-2">
      <FormField label={`Choose a ${what}`} className="min-w-48 flex-1">
        {(control) => (
          <SelectField {...control} value={picked ? chosen : ""} onValueChange={setChosen} options={options.map((o) => ({ value: o.value, label: o.subtitle ? `${o.label} (${o.subtitle})` : o.label }))} placeholder={loading ? "Loading…" : `Choose a ${what}`} />
        )}
      </FormField>
      <Button
        type="button"
        variant="outline"
        disabled={!picked}
        onClick={() => {
          if (!picked) return;
          onAdd({ input: { kind, id: picked.value }, label: picked.label, subtitle: picked.subtitle, status: null, keepable: true });
          setChosen("");
        }}
      >
        <Plus aria-hidden /> Add
      </Button>
    </div>
  );
}

function AddRange({ onAdd }: { onAdd: (d: DraftReference) => void }) {
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [tried, setTried] = useState(false);
  const error = approxError(start, "the start") ?? approxError(end || start, "the end") ?? rangeError(start, end || start);
  return (
    <div className="flex flex-wrap items-start gap-2">
      <ApproxDateField label="From" value={start} onChange={setStart} error={tried ? approxError(start, "the start") : null} />
      <ApproxDateField label="To" optional value={end} onChange={setEnd} error={tried && end ? (approxError(end, "the end") ?? rangeError(start, end)) : null} />
      <Button
        type="button"
        variant="outline"
        className="mt-6"
        onClick={() => {
          setTried(true);
          if (error) return;
          const to = end || start;
          onAdd({ input: { kind: "range", start, end: to }, label: to === start ? approxLabel(start) : `${approxLabel(start)} to ${approxLabel(to)}`, subtitle: null, status: null, keepable: true });
          setStart("");
          setEnd("");
          setTried(false);
        }}
      >
        <Plus aria-hidden /> Add
      </Button>
    </div>
  );
}

export function ReferencesField({ value, onChange, excludeChapter = null }: { value: DraftReference[]; onChange: (next: DraftReference[]) => void; excludeChapter?: string | null }) {
  const [kind, setKind] = useState<AddKind>("music");
  const full = value.length >= MAX_REFERENCES;
  const add = (d: DraftReference) => {
    if (full || value.some((v) => referenceIdentity(v.input) === referenceIdentity(d.input))) return;
    onChange([...value, d]);
  };
  const dropped = value.filter((v) => !v.keepable).length;
  return (
    <fieldset className="grid min-w-0 gap-3 rounded-xl border p-3">
      <legend className="px-1 text-sm font-medium">
        What it refers to <span className="font-normal text-muted-foreground">(optional)</span>
      </legend>
      {value.length > 0 ? (
        <ul className="grid gap-1.5" aria-label="References">
          {value.map((v) => {
            const key = v.keepable ? referenceIdentity(v.input) : `${v.label}-${v.status}`;
            return (
              <li key={key} className="flex min-w-0 items-center gap-2 rounded-lg border bg-background/40 py-1 pr-1 pl-3 text-sm" data-testid="timemachine-ref-draft">
                <span className="grid min-w-0 flex-1">
                  <span className="truncate font-medium">{v.label}</span>
                  <span className="truncate text-xs text-muted-foreground">{[REFERENCE_KIND_LABELS[v.input.kind], v.subtitle, v.status].filter(Boolean).join(" · ")}</span>
                </span>
                <Button type="button" variant="ghost" size="icon-sm" aria-label={`Remove ${v.label}`} onClick={() => onChange(value.filter((x) => x !== v))}>
                  <X aria-hidden />
                </Button>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">Recordings, albums, artists, playlists, eras, chapters or dates this is about.</p>
      )}
      {dropped > 0 && <p className="text-xs text-muted-foreground">Saving changes to the references leaves out {dropped === 1 ? "the one" : `the ${dropped}`} that can’t be referred to again (deleted, or hidden from you now).</p>}
      {full ? (
        <p className="text-sm text-muted-foreground">At most {MAX_REFERENCES} references.</p>
      ) : (
        <div className="grid gap-3">
          <FormField label="Add" className="w-full min-[420px]:w-56">
            {(control) => <SelectField {...control} value={kind} onValueChange={setKind} options={ADD_KINDS} />}
          </FormField>
          {kind === "music" && <AddMusic onAdd={add} />}
          {(kind === "playlist" || kind === "era" || kind === "chapter") && <AddFromList key={kind} kind={kind} onAdd={add} excludeChapter={excludeChapter} />}
          {kind === "range" && <AddRange onAdd={add} />}
        </div>
      )}
    </fieldset>
  );
}

const STATUS_TONE = { available: "good", unavailable: "warning", gone: "neutral", hidden: "neutral" } as const;

export function ReferencesView({ refs, contextId, name }: { refs: Reference[]; contextId: string; name: string }) {
  const built = { eras: timeMachinePageBuilt("eras"), chapters: timeMachinePageBuilt("chapters") };
  const items: TimeMachineItem[] = refs.filter((r) => (r.kind === "track" || r.kind === "recording") && r.item && r.status !== "hidden").map((r, i) => ({ ...(r.item as TimeMachineItem), position: i }));
  const others = refs.filter((r) => !((r.kind === "track" || r.kind === "recording") && r.item && r.status !== "hidden"));
  if (refs.length === 0) return null;
  return (
    <div className="grid min-w-0 gap-4" data-testid="timemachine-references">
      {items.length > 0 && (
        <div className="grid min-w-0 gap-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 className="text-sm font-semibold">Music</h4>
            <ItemActions items={items} label={name} contextId={contextId} playlistName={name} />
          </div>
          <ItemList items={items} label={`Music in ${name}`} contextId={contextId} evidence={false} numbering="index" selectable={false} />
        </div>
      )}
      {others.length > 0 && (
        <ul className="grid gap-1.5" aria-label="Also refers to">
          {others.map((r) => {
            const href = referenceHref(r, built);
            const detail = referenceDetail(r);
            const label = r.label ?? r.status_label ?? REFERENCE_KIND_LABELS[r.kind];
            return (
              <li key={r.id} className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border px-3 py-2 text-sm" data-testid="timemachine-reference">
                <span className="grid min-w-0 flex-1">
                  {href ? (
                    <Link href={href} className="truncate rounded font-medium underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                      {label}
                    </Link>
                  ) : (
                    <span className="truncate font-medium">{label}</span>
                  )}
                  <span className="truncate text-xs text-muted-foreground">{[REFERENCE_KIND_LABELS[r.kind], detail].filter(Boolean).join(" · ")}</span>
                </span>
                {r.status !== "available" && r.status_label && <ToneBadge tone={STATUS_TONE[r.status]}>{r.status_label}</ToneBadge>}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
