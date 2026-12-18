"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, History, LayoutTemplate, Sparkles } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useReducer, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { playlistsApi, smartPlaylistsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { SmartConfig, SmartFieldCatalog, SmartPlaylist, SmartSortDirection, SmartTemplate } from "@/lib/api/types";
import { invalidatePlaylist } from "@/lib/library/use-playlists";
import { formatLongDuration } from "@/lib/library/track-mapping";
import { orderSummary, ruleSummary, sortLabel } from "@/lib/smart/format";
import { fromApi, mapRuleErrors, newCondition, newGroup, rulesReducer, toApi, type EditorGroup } from "@/lib/smart/rules";
import { parseRulesParam } from "@/lib/discovery/discovery";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { RuleBuilder } from "./rule-builder";
import { useRuleLookup } from "./use-rule-lookup";

export function useSmartCatalog() {
  return useQuery({ queryKey: queryKeys.smartFields, queryFn: smartPlaylistsApi.fields, staleTime: 10 * 60_000 });
}

export function useSmartTemplates(enabled = true) {
  return useQuery({ queryKey: queryKeys.smartTemplates, queryFn: smartPlaylistsApi.templates, staleTime: 5 * 60_000, enabled });
}

function TemplatePicker({ catalog, onPick }: { catalog: SmartFieldCatalog; onPick: (t: SmartTemplate) => void }) {
  const [open, setOpen] = useState(false);
  const templates = useSmartTemplates(open);
  const { lookup } = useRuleLookup(null);
  return (
    <>
      <Button type="button" variant="outline" onClick={() => setOpen(true)}>
        <LayoutTemplate aria-hidden /> Start from a template
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-xl">
          <DialogHeader>
            <DialogTitle>Start from a template</DialogTitle>
            <DialogDescription>Templates fill in the rules; you can change anything before saving.</DialogDescription>
          </DialogHeader>
          {templates.isPending ? (
            <Skeleton className="h-48" />
          ) : templates.isError ? (
            <ErrorState error={templates.error} title="Couldn’t load templates" onRetry={() => void templates.refetch()} />
          ) : (
            <ul className="grid gap-2" aria-label="Templates">
              {templates.data.items.map((t) => (
                <li key={t.name}>
                  <button
                    type="button"
                    onClick={() => {
                      onPick(t);
                      setOpen(false);
                    }}
                    className="grid w-full gap-0.5 rounded-xl border bg-card p-3 text-left outline-none hover:border-foreground/30 focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <span className="text-sm font-medium">{t.name}</span>
                    <span className="text-xs text-muted-foreground">{t.description}</span>
                    <span className="text-xs text-muted-foreground/80">{ruleSummary(t.rules, catalog.fields, lookup)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          <p className="text-sm">
            <Link href="/templates?kind=smart_playlist" className="font-medium text-brand-text underline-offset-4 hover:underline">
              More smart playlist templates in the Sonara registry
            </Link>
          </p>
        </DialogContent>
      </Dialog>
    </>
  );
}

function Preview({ config, catalogReady, onErrors }: { config: SmartConfig; catalogReady: boolean; onErrors: (fields: Record<string, string> | null) => void }) {
  const key = JSON.stringify(config);
  const debounced = useDebouncedValue(key, 500);
  const preview = useQuery({
    queryKey: queryKeys.smartPreview(debounced),
    queryFn: ({ signal }) => smartPlaylistsApi.preview(JSON.parse(debounced) as SmartConfig, signal),
    enabled: catalogReady,
    placeholderData: keepPreviousData,
    retry: false,
    staleTime: 15_000,
  });
  const fieldErrors = preview.isError && isApiError(preview.error) && Object.keys(preview.error.fields).length ? preview.error.fieldErrors : null;
  useEffect(() => {
    onErrors(fieldErrors);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- report only when the error set changes
  }, [JSON.stringify(fieldErrors)]);
  const stale = key !== debounced || preview.isFetching;
  return (
    <section className="grid min-w-0 content-start gap-3 rounded-2xl border bg-card p-4" aria-labelledby="preview-title" aria-busy={stale} data-testid="smart-preview">
      <h2 id="preview-title" className="text-base font-semibold tracking-tight">
        Preview
      </h2>
      {preview.isPending ? (
        <Skeleton className="h-24" />
      ) : preview.isError && !fieldErrors ? (
        <ErrorState error={preview.error} title="Couldn’t preview these rules" onRetry={() => void preview.refetch()} />
      ) : fieldErrors ? (
        <p className="text-sm text-muted-foreground">Fix the highlighted rules to see a preview.</p>
      ) : preview.data ? (
        <>
          <p className="text-sm" aria-live="polite">
            <span className="text-2xl font-semibold tabular-nums" data-testid="preview-matched">
              {preview.data.matched.toLocaleString()}
            </span>{" "}
            track{preview.data.matched === 1 ? "" : "s"} match
            {stale && <span className="ml-2 text-xs text-muted-foreground">updating…</span>}
          </p>
          <p className="text-xs text-muted-foreground" data-testid="preview-size">
            The playlist would have {preview.data.track_count.toLocaleString()} track{preview.data.track_count === 1 ? "" : "s"}
            {preview.data.duration_ms > 0 ? `, ${formatLongDuration(preview.data.duration_ms)}` : ""}
            {preview.data.track_count < preview.data.matched ? " (limits applied)" : ""}.
          </p>
          {preview.data.tracks.length > 0 && (
            <ol className="grid gap-1" aria-label="First tracks">
              {preview.data.tracks.slice(0, 12).map((t, i) => (
                <li key={t.id} className="flex min-w-0 items-center gap-2.5 text-sm">
                  <span className="w-5 shrink-0 text-right font-mono text-xs tabular-nums text-muted-foreground">{i + 1}</span>
                  <Artwork src={t.artwork_url} size={64} className="size-8 shrink-0" sizes="32px" />
                  <span className="grid min-w-0">
                    <span className="truncate">{t.title}</span>
                    <span className="truncate text-xs text-muted-foreground">{t.artists.map((a) => a.name).join(", ")}</span>
                  </span>
                </li>
              ))}
            </ol>
          )}
          {preview.data.tracks.length > 12 && <p className="text-xs text-muted-foreground">and more…</p>}
        </>
      ) : null}
    </section>
  );
}

interface FormState {
  name: string;
  description: string;
  sort: string;
  direction: SmartSortDirection;
  limitTracks: number | null;
  limitMinutes: number | null;
}

function EditorForm({ catalog, existing, initialTemplate }: { catalog: SmartFieldCatalog; existing?: SmartPlaylist; initialTemplate?: SmartTemplate }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const limits = useMemo(() => ({ maxDepth: catalog.max_depth, maxConditions: catalog.max_conditions }), [catalog]);
  const reducer = useMemo(() => rulesReducer(limits), [limits]);
  const [root, dispatch] = useReducer(reducer, null, (): EditorGroup => {
    if (existing) return fromApi(existing.rules);
    if (initialTemplate) return fromApi(initialTemplate.rules);
    return newGroup("all", [newCondition(catalog.fields.find((f) => f.name === "genre") ?? catalog.fields[0])]);
  });
  const [form, setForm] = useState<FormState>(() => ({
    name: existing?.playlist.name ?? initialTemplate?.name ?? "",
    description: existing?.playlist.description ?? initialTemplate?.description ?? "",
    sort: existing?.sort ?? initialTemplate?.sort ?? "added",
    direction: existing?.sort_direction ?? initialTemplate?.sort_direction ?? "desc",
    limitTracks: existing?.limit_tracks ?? initialTemplate?.limit_tracks ?? null,
    limitMinutes: existing?.limit_minutes ?? null,
  }));
  const [extraLabels, setExtraLabels] = useState<Record<string, string>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [previewErrors, setPreviewErrors] = useState<Record<string, string> | null>(null);
  const apiRules = useMemo(() => toApi(root), [root]);
  const { labels } = useRuleLookup(existing?.rules, extraLabels);
  const config: SmartConfig = {
    rules: apiRules,
    sort: form.sort,
    sort_direction: form.direction,
    limit_tracks: form.limitTracks,
    limit_minutes: form.limitMinutes,
  };
  const ruleErrors = mapRuleErrors(root, { ...(previewErrors ?? {}), ...errors });
  const personal = (function uses(group: typeof apiRules): boolean {
    return group.rules.some((n) => ("rules" in n ? uses(n) : Boolean(catalog.fields.find((f) => f.name === n.field)?.personal)));
  })(apiRules);

  const applyTemplate = (t: SmartTemplate) => {
    dispatch({ type: "reset", root: fromApi(t.rules) });
    setForm((f) => ({ ...f, name: f.name.trim() ? f.name : t.name, description: f.description.trim() ? f.description : t.description, sort: t.sort, direction: t.sort_direction, limitTracks: t.limit_tracks ?? f.limitTracks }));
    setErrors({});
  };

  const save = useMutation({
    mutationFn: async () => {
      if (!existing) {
        return smartPlaylistsApi.create({ ...config, name: form.name.trim(), description: form.description.trim() });
      }
      const saved = await smartPlaylistsApi.update(existing.playlist.id, config);
      if (form.name.trim() !== existing.playlist.name || form.description.trim() !== existing.playlist.description) {
        await playlistsApi.update(existing.playlist.id, { name: form.name.trim(), description: form.description.trim() });
      }
      return saved;
    },
    onSuccess: (saved) => {
      invalidatePlaylist(queryClient, saved.playlist.id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.smartPlaylist(saved.playlist.id) });
      toast.success(existing ? "Rules saved; the playlist has been refreshed." : `Created “${saved.playlist.name}”`);
      router.push(`/playlists/${saved.playlist.id}`);
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) {
        setErrors(error.fieldErrors);
        toast.error("Check the highlighted rules.");
      } else setErrors({ form: errorMessage(error, "Couldn’t save the smart playlist.") });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next: Record<string, string> = {};
    if (!form.name.trim()) next.name = "Give the playlist a name.";
    if (form.limitTracks !== null && (!Number.isInteger(form.limitTracks) || form.limitTracks < 1 || form.limitTracks > catalog.max_tracks))
      next.limit_tracks = `Use 1–${catalog.max_tracks.toLocaleString()}, or leave it empty.`;
    if (form.limitMinutes !== null && (!Number.isInteger(form.limitMinutes) || form.limitMinutes < 1 || form.limitMinutes > 6000)) next.limit_minutes = "Use 1–6,000, or leave it empty.";
    setErrors(next);
    if (Object.keys(next).length === 0) save.mutate();
  };

  const other = ruleErrors.other;
  return (
    <form noValidate onSubmit={submit} className="grid min-w-0 gap-6 lg:grid-cols-[minmax(0,1fr)_20rem] lg:items-start">
      <div className="grid min-w-0 gap-6">
        <FormAlert>{other.form}</FormAlert>
        <div className="grid min-w-0 gap-4 sm:grid-cols-2">
          <FormField label="Name" error={other.name}>
            {(control) => <Input {...control} value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} maxLength={200} />}
          </FormField>
          <FormField label="Description" optional error={other.description}>
            {(control) => <Input {...control} value={form.description} onChange={(e) => setForm((f) => ({ ...f, description: e.target.value }))} maxLength={2000} />}
          </FormField>
        </div>

        <section className="grid min-w-0 gap-3" aria-labelledby="rules-title">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="rules-title" className="text-base font-semibold tracking-tight">
              Rules
            </h2>
            {!existing && <TemplatePicker catalog={catalog} onPick={applyTemplate} />}
          </div>
          <RuleBuilder
            root={root}
            dispatch={dispatch}
            catalog={catalog}
            errors={ruleErrors.byNode}
            labels={labels}
            onLabel={(id, label) => setExtraLabels((l) => ({ ...l, [id]: label }))}
          />
          {personal && (
            <p className="flex items-start gap-2 rounded-xl border bg-background/40 p-3 text-xs text-muted-foreground">
              <History className="mt-0.5 size-3.5 shrink-0" aria-hidden />
              These rules use your listening history (plays, likes, ratings), so the playlist follows your own listening, even when others view it.
            </p>
          )}
        </section>

        <section className="grid min-w-0 gap-3" aria-labelledby="order-title">
          <h2 id="order-title" className="text-base font-semibold tracking-tight">
            Order and size
          </h2>
          <div className="grid min-w-0 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <FormField label="Sort by" error={other.sort}>
              {(control) => <SelectField {...control} value={form.sort} onValueChange={(sort) => setForm((f) => ({ ...f, sort }))} options={catalog.sorts.map((s) => ({ value: s, label: sortLabel(s) }))} />}
            </FormField>
            <FormField label="Direction" error={other.sort_direction}>
              {(control) => (
                <SelectField
                  {...control}
                  value={form.direction}
                  onValueChange={(direction) => setForm((f) => ({ ...f, direction }))}
                  options={[
                    { value: "desc", label: "Descending" },
                    { value: "asc", label: "Ascending" },
                  ]}
                  disabled={form.sort === "random"}
                />
              )}
            </FormField>
            <FormField label="Most tracks" optional error={other.limit_tracks}>
              {(control) => (
                <NumberInput {...control} value={form.limitTracks} onValueChange={(v) => setForm((f) => ({ ...f, limitTracks: Number.isNaN(v) ? null : v }))} suffix="tracks" />
              )}
            </FormField>
            <FormField label="Most minutes" optional error={other.limit_minutes}>
              {(control) => (
                <NumberInput {...control} value={form.limitMinutes} onValueChange={(v) => setForm((f) => ({ ...f, limitMinutes: Number.isNaN(v) ? null : v }))} suffix="min" />
              )}
            </FormField>
          </div>
          <p className="text-xs text-muted-foreground">
            {orderSummary({ sort: form.sort, sort_direction: form.direction, limit_tracks: form.limitTracks, limit_minutes: form.limitMinutes })}.
            {form.sort === "random" && " Random order stays the same until you reshuffle."}
          </p>
        </section>

        <div className="flex flex-wrap justify-end gap-2 border-t pt-4">
          <Button type="button" variant="outline" onClick={() => router.back()}>
            Cancel
          </Button>
          <Button type="submit" disabled={save.isPending}>
            <Sparkles aria-hidden /> {save.isPending ? "Saving…" : existing ? "Save rules" : "Create smart playlist"}
          </Button>
        </div>
      </div>
      <div className="lg:sticky lg:top-20">
        <Preview config={config} catalogReady onErrors={setPreviewErrors} />
      </div>
    </form>
  );
}

/** Create (or edit the rules of) a smart playlist. */
export function SmartPlaylistEditor({ playlistId }: { playlistId?: string }) {
  const catalog = useSmartCatalog();
  const params = useSearchParams();
  const templateName = playlistId ? null : params.get("template");
  const templates = useSmartTemplates(Boolean(templateName));
  const existing = useQuery({ queryKey: queryKeys.smartPlaylist(playlistId ?? ""), queryFn: () => smartPlaylistsApi.get(playlistId!), enabled: Boolean(playlistId) });
  // From a phrase search ("Save as smart playlist"): ?rules=<json>&name=<query>.
  const fromSearch = useMemo(() => {
    const rules = playlistId ? null : parseRulesParam(params.get("rules"));
    return rules ? { name: params.get("name") ?? "", description: "", rules, sort: "added", sort_direction: "desc" as const } : undefined;
  }, [params, playlistId]);
  const template = fromSearch ?? (templateName ? templates.data?.items.find((t) => t.name === templateName) : undefined);
  const waiting = catalog.isPending || (playlistId && existing.isPending) || (templateName && templates.isPending);

  return (
    <div className="grid min-w-0 gap-6 pt-4">
      <Link
        href={playlistId ? `/playlists/${playlistId}` : "/smart-playlists"}
        className="inline-flex w-fit items-center gap-1 rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ArrowLeft className="size-4" aria-hidden /> {playlistId ? "Back to the playlist" : "Smart playlists"}
      </Link>
      <div className="grid gap-1">
        <h1 className="text-2xl font-semibold tracking-[-0.02em] md:text-3xl">{playlistId ? "Edit smart playlist" : "New smart playlist"}</h1>
        <p className="max-w-2xl text-sm text-muted-foreground text-pretty">
          Smart playlists update themselves: whenever music, metadata or your listening changes, matching tracks are added and others drop out.
        </p>
      </div>
      {waiting ? (
        <Skeleton className="h-96" />
      ) : catalog.isError ? (
        <ErrorState error={catalog.error} title="Couldn’t load the rule fields" onRetry={() => void catalog.refetch()} />
      ) : existing.isError ? (
        <ErrorState error={existing.error} title="Couldn’t load this smart playlist" onRetry={() => void existing.refetch()} />
      ) : existing.data && !existing.data.playlist.is_owner ? (
        <ErrorState error={new Error("Only the owner can change the rules. Duplicate it for an editable copy.")} title="This isn’t your playlist" />
      ) : existing.data?.insights ? (
        <ErrorState error={new Error("Sonara Insights fills it once a day. Make a smart playlist of your own to choose the rules.")} title="This playlist has no rules" />
      ) : (
        catalog.data && <EditorForm key={existing.data?.playlist.id ?? template?.name ?? "new"} catalog={catalog.data} existing={existing.data} initialTemplate={template} />
      )}
    </div>
  );
}
