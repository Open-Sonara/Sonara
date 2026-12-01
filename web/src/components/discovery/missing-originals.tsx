"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Check, CircleSlash, Download, ExternalLink, EyeOff, Pause, Play, RotateCcw, Search, Sparkles, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { TypeBadge, useVersionTypes } from "@/components/versions/versions";
import { discoveryApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { MissingOriginal, MissingOriginalAction } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { WISHLIST_STATUS } from "@/lib/discovery/external";
import { ACTION_LABELS, AVAILABILITY_TEXT, bulkActions, bulkResultText, identityText, MISSING_FILTERS, MISSING_STATUS, recordingRefText, relationshipText, rowActions, type MissingPermissions } from "@/lib/discovery/missing-originals";
import { playTracks } from "@/lib/library/play";
import { formatDuration } from "@/lib/utils/format";
import { confidenceText } from "@/lib/versions/versions";
import { usePreview } from "./external-items";

const PAGE = 50;
const ICONS: Partial<Record<MissingOriginalAction, typeof Check>> = {
  wishlist: BookmarkPlus,
  acquire: Download,
  find_source: Search,
  search: Search,
  confirm: Check,
  reject: X,
  ignore: EyeOff,
  unignore: RotateCcw,
  dismiss: CircleSlash,
  always: Sparkles,
};

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid min-w-0 gap-0.5">
      <dt className="text-[0.7rem] font-medium tracking-wide text-muted-foreground uppercase">{label}</dt>
      <dd className="min-w-0 text-sm break-words">{children}</dd>
    </div>
  );
}

function Row({ row, perms, selected, onSelect, onAct, busy, preview }: { row: MissingOriginal; perms: MissingPermissions; selected: boolean; onSelect: (on: boolean) => void; onAct: (action: MissingOriginalAction) => void; busy: boolean; preview: ReturnType<typeof usePreview> }) {
  const catalog = useVersionTypes().data?.items ?? [];
  const t = row.track;
  const c = row.candidate;
  const r = c?.recording;
  const status = MISSING_STATUS[row.status];
  const mine = row.wishlist ? WISHLIST_STATUS[row.wishlist.status] : null;
  const history = [recordingRefText("Earliest known", row.earliest), recordingRefText("Best known", row.best_known), recordingRefText("Direct source", row.direct_source)].filter((x): x is string => Boolean(x));
  return (
    <li className="grid min-w-0 gap-3 rounded-xl border bg-card p-3" data-testid="missing-original" data-track-id={t.id} data-status={row.status}>
      <div className="flex min-w-0 items-start gap-3">
        <Checkbox checked={selected} onCheckedChange={(v) => onSelect(v === true)} aria-label={`Select ${t.title}`} className="mt-3" />
        <Artwork src={t.artwork_url} size={64} className="size-12" sizes="48px" />
        <div className="grid min-w-0 flex-1 gap-1">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <Link href={`/tracks/${t.id}`} className="min-w-0 truncate font-medium underline-offset-4 hover:underline">
              {t.title}
            </Link>
            {row.version_types.map((s) => (
              <TypeBadge key={s} slug={s} catalog={catalog} />
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <ToneBadge tone={status.tone}>{status.label}</ToneBadge>
            {row.confirmed && <ToneBadge tone="good">Confirmed by a person</ToneBadge>}
          </div>
        </div>
        <Button size="icon-sm" variant="ghost" aria-label={`Play ${t.title}`} onClick={() => playTracks([t])}>
          <Play aria-hidden />
        </Button>
      </div>
      <dl className="grid min-w-0 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Field label="Performing artist">{t.artists.map((a) => a.name).join(", ") || "Unknown"}</Field>
        <Field label="Original artist">
          {row.original_artist ?? "Unknown"}
          <span className="block text-xs text-muted-foreground">{identityText(row.identity)}</span>
        </Field>
        <Field label="Relationship">{relationshipText(row)}</Field>
        <Field label="Match confidence">{c ? confidenceText(row.confidence) || "Unknown" : "No candidate"}</Field>
        <Field label="Original candidate">
          {r ? (
            <>
              {r.title}
              <span className="block text-xs text-muted-foreground">{[r.artists.join(", "), r.album, r.release_year, r.duration_ms ? formatDuration(r.duration_ms / 1000) : null].filter(Boolean).join(" · ")}</span>
            </>
          ) : (
            <span className="text-muted-foreground">{row.original_title ? `“${row.original_title}”, not found yet` : "Not found yet"}</span>
          )}
        </Field>
        <Field label="Source availability">{row.availability ? <ToneBadge tone={AVAILABILITY_TEXT[row.availability].tone}>{AVAILABILITY_TEXT[row.availability].label}</ToneBadge> : <span className="text-muted-foreground">No candidate</span>}</Field>
        <Field label="Acquisition status">
          {mine ? (
            <>
              <ToneBadge tone={mine.tone}>{mine.label}</ToneBadge>
              {row.wishlist?.message && <span className="block text-xs text-muted-foreground">{row.wishlist.message}</span>}
            </>
          ) : (
            <span className="text-muted-foreground">Not on your wishlist</span>
          )}
        </Field>
        <Field label="Found on">
          {r && r.links.length > 0 ? (
            <span className="flex flex-wrap gap-x-2">
              {r.links.map((l) => (
                <a key={l.url} href={l.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 underline underline-offset-4">
                  {l.name}
                  <ExternalLink className="size-3" aria-hidden />
                  <span className="sr-only">(opens in a new tab)</span>
                </a>
              ))}
            </span>
          ) : (
            <span className="text-muted-foreground">—</span>
          )}
        </Field>
      </dl>
      {history.length > 0 && (
        <ul className="grid gap-0.5 text-xs text-muted-foreground" aria-label="Recordings of the song">
          {history.map((h) => (
            <li key={h}>{h}</li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-1.5">
        {r?.preview_url && c && (
          <Button size="sm" variant="outline" aria-pressed={preview.playing === c.id} onClick={() => preview.toggle(c.id, r.preview_url!)} data-testid="missing-preview">
            {preview.playing === c.id ? <Pause aria-hidden /> : <Play aria-hidden />} Preview the original
          </Button>
        )}
        {rowActions(row, perms).map((action) => {
          const Icon = ICONS[action] ?? Check;
          return (
            <Button key={action} size="sm" variant={action === "acquire" || action === "confirm" ? "outline" : "ghost"} disabled={busy} onClick={() => onAct(action)}>
              <Icon aria-hidden /> {ACTION_LABELS[action]}
            </Button>
          );
        })}
      </div>
    </li>
  );
}

/** Phase 33 (§48.12): versions whose original isn't in the library, with what was found and what to do about it. */
export function MissingOriginals() {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const perms: MissingPermissions = { canStream: hasPermission(user, "library.stream"), canAcquire: hasPermission(user, "acquisition.request"), canReview: hasPermission(user, "metadata.edit") };
  const catalog = useVersionTypes().data?.items ?? [];
  const [status, setStatus] = useState("open");
  const [versionType, setVersionType] = useState("all");
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<string[]>([]);
  const preview = usePreview();
  useEffect(() => {
    const t = window.setTimeout(() => setDebounced(q.trim()), 300);
    return () => window.clearTimeout(t);
  }, [q]);
  const query = { status, version_type: versionType === "all" ? undefined : versionType, q: debounced || undefined, limit: PAGE, offset };
  const list = useQuery({ queryKey: ["missing-originals", query], queryFn: () => discoveryApi.missingOriginals(query), placeholderData: keepPreviousData });
  const act = useMutation({
    mutationFn: ({ ids, action }: { ids: string[]; action: MissingOriginalAction }) => discoveryApi.missingOriginalsAction(ids, action),
    onSuccess: (out, v) => {
      const failed = out.items.some((r) => !r.ok);
      toast[failed ? "warning" : "success"](bulkResultText(v.action, out.items));
      setSelected([]);
      void queryClient.invalidateQueries({ queryKey: ["missing-originals"] });
      void queryClient.invalidateQueries({ queryKey: ["me", "wishlist"] });
      if (v.action === "always") void queryClient.invalidateQueries({ queryKey: ["me", "discovery-preferences"] });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t do that.")),
  });
  const items = list.data?.items ?? [];
  const total = list.data?.total ?? 0;
  const counts = list.data?.counts;
  const pageIds = items.map((i) => i.track.id);
  const allPicked = pageIds.length > 0 && pageIds.every((id) => selected.includes(id));
  const reset = () => {
    setOffset(0);
    setSelected([]);
  };
  const typeOptions = [{ value: "all", label: "Every version type" }, ...catalog.filter((t) => t.category !== "original" && t.category !== "release").map((t) => ({ value: t.slug, label: t.name }))];
  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid="missing-originals">
      <PageHeader title="Missing originals" description="Covers, remixes, nightcore and other versions whose original isn’t in the library, with the best match Sonara found on your services. Nothing is acquired or linked until you or your settings say so." className="pb-0" />
      <div className="flex min-w-0 flex-wrap items-end gap-3">
        <FormField label="Show" className="w-full sm:w-48">
          {(control) => (
            <SelectField
              {...control}
              value={status}
              onValueChange={(v) => {
                setStatus(v);
                reset();
              }}
              options={MISSING_FILTERS.map((f) => ({ value: f.value, label: counts && f.value in counts ? `${f.label} (${counts[f.value as keyof typeof counts]})` : f.label }))}
            />
          )}
        </FormField>
        <FormField label="Version type" className="w-full sm:w-56">
          {(control) => (
            <SelectField
              {...control}
              value={versionType}
              onValueChange={(v) => {
                setVersionType(v);
                reset();
              }}
              options={typeOptions}
            />
          )}
        </FormField>
        <FormField label="Search" className="w-full sm:w-64">
          {(control) => (
            <Input
              {...control}
              value={q}
              onChange={(e) => {
                setQ(e.target.value);
                reset();
              }}
              placeholder="Title or artist"
              maxLength={200}
            />
          )}
        </FormField>
      </div>
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the missing originals" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Search} title={status === "open" && !debounced && versionType === "all" ? "No missing originals" : "Nothing matches"} description={status === "open" ? "When a version’s original isn’t in the library, it’s listed here. Sonara looks for originals every hour." : undefined} />
      ) : (
        <>
          <div className="flex min-w-0 flex-wrap items-center gap-2 rounded-xl border bg-muted/30 p-2" role="toolbar" aria-label="Selected missing originals" data-testid="missing-bulk">
            <div className="flex items-center gap-2 px-1">
              <Checkbox id="missing-all" checked={allPicked} onCheckedChange={(v) => setSelected(v === true ? pageIds : [])} />
              <label htmlFor="missing-all" className="text-sm">
                {selected.length > 0 ? `${selected.length} selected` : "Select all on this page"}
              </label>
            </div>
            {bulkActions(perms).map((action) => {
              const Icon = ICONS[action] ?? Check;
              return (
                <Button key={action} size="sm" variant="outline" disabled={selected.length === 0 || act.isPending || (action === "search" && selected.length > 20)} onClick={() => act.mutate({ ids: selected, action })}>
                  <Icon aria-hidden /> {ACTION_LABELS[action]}
                </Button>
              );
            })}
          </div>
          <p className="text-sm text-muted-foreground" aria-live="polite">
            {total.toLocaleString("en-US")} version{total === 1 ? "" : "s"}
            {total > PAGE ? `, showing ${offset + 1}–${Math.min(offset + PAGE, total)}` : ""}
          </p>
          <ul className="grid gap-3" data-testid="missing-originals-list">
            {items.map((row) => (
              <Row
                key={row.track.id}
                row={row}
                perms={perms}
                preview={preview}
                busy={act.isPending}
                selected={selected.includes(row.track.id)}
                onSelect={(on) => setSelected((s) => (on ? [...s, row.track.id] : s.filter((x) => x !== row.track.id)))}
                onAct={(action) => act.mutate({ ids: [row.track.id], action })}
              />
            ))}
          </ul>
          {total > PAGE && (
            <div className="flex gap-2">
              <Button variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
                Previous
              </Button>
              <Button variant="outline" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>
                Next
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
