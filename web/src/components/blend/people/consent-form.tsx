"use client";

/**
 * Sonara Blend (Phase 42), W1: choosing what you share with a Blend, the same everywhere: when you start one, when you
 * join, and in "My privacy". Every switch with what it does and whether the Blend asks for it; staying anonymous and its
 * limits in a small group; "only from today on"; and beside it a preview of your own music exactly as the Blend would
 * get it with these choices (`POST /blends/privacy/preview`: it reads your stored taste and stores nothing). The form
 * itself sends nothing: the page does, with every switch.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, Info } from "lucide-react";
import { type ReactNode, useEffect, useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { retryBlends } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import { type BlendPreview, type ConsentSwitch, contributes, peopleApi, today } from "@/lib/blend/people";
import type { BlendChoices, BlendWarning } from "@/lib/blend/types";
import { cn } from "@/lib/utils";
import { formatDate } from "@/lib/utils/format";

/** The choices a preview was asked for (the query key: equal choices share an answer). */
function choicesKey(choices: BlendChoices): string {
  const sharing = Object.keys(choices.sharing)
    .sort()
    .map((k) => `${k}:${choices.sharing[k] ? 1 : 0}`)
    .join(",");
  return `${sharing}|${choices.anonymous ? 1 : 0}|${choices.history_from ?? ""}`;
}

/** The value, once it stopped changing for `ms`. */
function useSettled<T>(value: T, ms = 400): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(value), ms);
    return () => window.clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

/** The preview for `choices`; `initial` is what the server sent with the consent for `initialChoices`. */
export function usePreview(choices: BlendChoices, initial: BlendPreview | null, initialChoices: BlendChoices | null, enabled = true) {
  const settled = useSettled(choices);
  const key = choicesKey(settled);
  const known = initial && initialChoices && choicesKey(initialChoices) === key ? initial : undefined;
  return useQuery({
    // under `taste`: a profile job that ends refreshes it
    queryKey: [...blendKeys.taste, "preview", key],
    queryFn: () => peopleApi.preview(settled),
    initialData: known,
    placeholderData: keepPreviousData,
    enabled,
    retry: retryBlends,
    staleTime: 30_000,
  });
}

function List({ title, items }: { title: string; items: string[] | undefined }) {
  if (!items || items.length === 0) return null;
  return (
    <div className="grid gap-1">
      <h4 className="text-xs font-medium text-muted-foreground">{title}</h4>
      <p className="text-sm text-pretty">{items.join(", ")}</p>
    </div>
  );
}

const DISLIKES: Record<string, string> = { tracks: "tracks", albums: "albums", artists: "artists", genres: "genres" };

/** Your own music as the Blend would get it. */
export function PreviewPanel({ preview, loading, onRebuilt }: { preview: BlendPreview | undefined; loading: boolean; onRebuilt?: () => void }) {
  const queryClient = useQueryClient();
  const rebuild = useMutation({
    mutationFn: peopleApi.rebuildTaste,
    onSuccess: () => {
      toast.success("Sonara is working out your taste. The preview fills in when it’s done.");
      void queryClient.invalidateQueries({ queryKey: blendKeys.taste });
      onRebuilt?.();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start working out your taste.")),
  });
  const id = useId();
  const dislikes = preview?.dislikes ? Object.entries(preview.dislikes).filter(([, n]) => n > 0) : [];
  return (
    <section aria-labelledby={id} aria-busy={loading || undefined} className="grid min-w-0 content-start gap-3 rounded-2xl border p-4" data-testid="blend-preview">
      <div className="grid gap-0.5">
        <h3 id={id} className="flex items-center gap-2 text-sm font-semibold">
          <Eye className="size-4 text-muted-foreground" aria-hidden /> What the Blend gets from you
        </h3>
        <p className="text-xs text-muted-foreground">Only you see this preview. Looking at it shares nothing.</p>
      </div>
      {!preview ? (
        <ListSkeleton rows={2} />
      ) : (
        <div className="grid gap-3" role="status" aria-live="polite">
          <p className="text-sm">{preview.message}</p>
          {preview.status === "none" && (
            <Button type="button" variant="outline" size="sm" className="justify-self-start" disabled={rebuild.isPending} onClick={() => rebuild.mutate()}>
              {rebuild.isPending ? "Starting…" : "Work out my taste now"}
            </Button>
          )}
          {preview.status === "ready" && (
            <>
              <p className="text-sm">
                <span className="text-muted-foreground">Shown as: </span>
                <span className="font-medium">{preview.name ? preview.name : "Participant, without your name"}</span>
              </p>
              {preview.enough === false && <p className="text-sm text-muted-foreground">Not much is known about your music yet, so it counts less in scores.</p>}
              {preview.stale && <p className="text-sm text-muted-foreground">Your latest listening isn’t counted yet.</p>}
              <List title="Artists" items={preview.artists?.map((a) => a.name)} />
              <List title="Tracks" items={preview.tracks?.map((t) => (t.artist ? `${t.title} (${t.artist})` : t.title))} />
              <List title="Albums" items={preview.albums?.map((a) => a.title)} />
              <List title="Genres" items={preview.genres?.map((g) => g.name)} />
              <List title="Moods" items={preview.moods?.map((m) => m.name)} />
              <List title="Decades" items={preview.decades} />
              <List title="Languages" items={preview.languages} />
              <List title="Forgotten favorites" items={preview.forgotten?.map((t) => (t.artist ? `${t.title} (${t.artist})` : t.title))} />
              {dislikes.length > 0 && <List title="What you don’t like (only counted, never named)" items={dislikes.map(([k, n]) => `${n.toLocaleString("en-US")} ${DISLIKES[k] ?? k}`)} />}
              <div className="grid gap-1">
                <h4 className="text-xs font-medium text-muted-foreground">Numbers about you</h4>
                <p className="text-sm">
                  {preview.statistics
                    ? `${preview.statistics.plays.toLocaleString("en-US")} plays, ${preview.statistics.plays_last_year.toLocaleString("en-US")} of them in the last year, ${preview.statistics.likes.toLocaleString("en-US")} likes`
                    : "None: listening statistics are off."}
                </p>
              </div>
              <div className="grid gap-1">
                <h4 className="text-xs font-medium text-muted-foreground">Listening history</h4>
                <p className="text-sm">
                  {preview.history
                    ? preview.history.from
                      ? `From ${formatDate(preview.history.from)} to ${formatDate(preview.history.to)}${preview.history.imported ? ", imported plays included" : ""}`
                      : "No plays yet."
                    : "Not used: only your likes, ratings and preferences count."}
                </p>
              </div>
              {preview.warnings && preview.warnings.length > 0 && (
                <ul className="grid gap-1 text-sm text-muted-foreground">
                  {preview.warnings.map((w) => (
                    <li key={w.code} className="flex items-start gap-2">
                      <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden /> {w.message}
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}

function SwitchItem({ item, checked, onChange, disabled, showAsked }: { item: Pick<ConsentSwitch, "id" | "label" | "description" | "requested">; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean; showAsked: boolean }) {
  const id = useId();
  return (
    <li className="flex items-start justify-between gap-4 py-2.5" data-testid="blend-switch">
      <div className="grid min-w-0 gap-0.5">
        <Label htmlFor={id} className="flex flex-wrap items-center gap-2 text-sm font-medium">
          {item.label}
          {showAsked && (item.requested ? <ToneBadge tone="neutral">The Blend asks for it</ToneBadge> : <span className="text-xs font-normal text-muted-foreground">Not asked for</span>)}
        </Label>
        <p id={`${id}-d`} className="text-[0.8rem] text-pretty text-muted-foreground">
          {item.description}
        </p>
      </div>
      <div className="pt-0.5">
        <Switch id={id} aria-describedby={`${id}-d`} checked={checked} onCheckedChange={onChange} disabled={disabled} data-testid={`blend-switch-${item.id}`} />
      </div>
    </li>
  );
}

export interface ConsentFormProps {
  switches: Pick<ConsentSwitch, "id" | "label" | "description" | "requested">[];
  value: BlendChoices;
  onChange: (value: BlendChoices) => void;
  /** Null: anonymity isn't a choice here (when you start a Blend, you're the only one). */
  anonymity: { offered: boolean; message: string } | null;
  notes?: BlendWarning[];
  /** Joining: take part or only listen along. */
  viewer?: { value: boolean; onChange: (value: boolean) => void };
  /** Show whether the Blend asks for each switch. */
  showAsked?: boolean;
  disabled?: boolean;
  preview: { data: BlendPreview | undefined; loading: boolean };
  /** Extra lines under the switches. */
  children?: ReactNode;
}

/** The switches, anonymity, "only from today on", taking part or listening along, and the preview beside them. */
export function ConsentForm({ switches, value, onChange, anonymity, notes = [], viewer, showAsked = true, disabled, preview, children }: ConsentFormProps) {
  const anonId = useId();
  const sinceId = useId();
  const roleId = useId();
  const listening = viewer?.value === true;
  const set = (id: string, on: boolean) => onChange({ ...value, sharing: { ...value.sharing, [id]: on } });
  const nothing = !contributes(value.sharing);
  const canBeAnonymous = anonymity !== null && (anonymity.offered || value.anonymous);
  return (
    <div className="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)] lg:items-start" data-testid="blend-consent-form">
      <div className="grid min-w-0 gap-4">
        {viewer && (
          <fieldset className="grid gap-2" disabled={disabled}>
            <legend className="mb-1 text-sm font-medium">How you take part</legend>
            {[
              { on: false, title: "With my taste", text: "Your music counts in the playlist, by the switches below." },
              { on: true, title: "Only listen along", text: "As a viewer: nothing about you is used, whatever the switches say. You can change it later." },
            ].map((option) => (
              <label key={String(option.on)} htmlFor={`${roleId}-${option.on}`} className="flex cursor-pointer items-start gap-2 rounded-lg p-1.5 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring">
                <input id={`${roleId}-${option.on}`} type="radio" name={roleId} checked={viewer.value === option.on} onChange={() => viewer.onChange(option.on)} className="mt-1 size-4 accent-[var(--foreground)]" />
                <span className="grid gap-0.5">
                  <span className="text-sm">{option.title}</span>
                  <span className="text-xs text-muted-foreground">{option.text}</span>
                </span>
              </label>
            ))}
          </fieldset>
        )}
        <fieldset className={cn("grid min-w-0", listening && "opacity-60")} disabled={disabled || listening}>
          <legend className="text-sm font-medium">What you share</legend>
          <p className="text-xs text-muted-foreground">Each switch is yours alone. Nobody in the Blend, and no administrator, can turn it on for you. You can change them at any time in My privacy.</p>
          <ul className="divide-y">
            {switches.map((s) => (
              <SwitchItem key={s.id} item={s} checked={value.sharing[s.id] === true} onChange={(on) => set(s.id, on)} disabled={disabled || listening} showAsked={showAsked} />
            ))}
          </ul>
        </fieldset>
        {nothing && !listening && (
          <div className="grid gap-2 rounded-lg border border-dashed p-3 text-sm" role="status" data-testid="blend-shares-nothing">
            <p>With favorite artists, tracks and genres all off, the Blend gets nothing about your music.</p>
            {viewer && (
              <Button type="button" variant="outline" size="sm" className="justify-self-start" onClick={() => viewer.onChange(true)}>
                Only listen along instead
              </Button>
            )}
          </div>
        )}
        {!listening && (
          <div className="grid gap-3">
            {anonymity && (
              <div className="grid gap-1">
                <div className="flex items-start gap-2">
                  <Checkbox id={anonId} checked={value.anonymous} onCheckedChange={(v) => onChange({ ...value, anonymous: v === true })} disabled={disabled || !canBeAnonymous} aria-describedby={`${anonId}-d`} className="mt-0.5" data-testid="blend-anonymous" />
                  <Label htmlFor={anonId} className="text-sm font-medium">
                    Take part without my name
                  </Label>
                </div>
                <p id={`${anonId}-d`} className="pl-6 text-[0.8rem] text-muted-foreground">
                  {anonymity.message} {anonymity.offered && "You appear as “Participant” beside tracks, votes and notes."}
                </p>
              </div>
            )}
            <div className="grid gap-1">
              <div className="flex items-start gap-2">
                <Checkbox
                  id={sinceId}
                  checked={value.history_from != null}
                  onCheckedChange={(v) => onChange({ ...value, history_from: v === true ? today() : null })}
                  disabled={disabled}
                  aria-describedby={`${sinceId}-d`}
                  className="mt-0.5"
                  data-testid="blend-history-from"
                />
                <Label htmlFor={sinceId} className="text-sm font-medium">
                  Only use my listening from today on
                </Label>
              </div>
              <p id={`${sinceId}-d`} className="pl-6 text-[0.8rem] text-muted-foreground">
                Listening before that day doesn’t count; likes and ratings still do. You can choose another day.
              </p>
              {value.history_from != null && (
                <div className="flex flex-wrap items-center gap-2 pl-6">
                  <Label htmlFor={`${sinceId}-day`} className="text-sm">
                    From
                  </Label>
                  <Input id={`${sinceId}-day`} type="date" className="w-44" max={today()} value={value.history_from} onChange={(e) => onChange({ ...value, history_from: e.target.value || today() })} disabled={disabled} />
                </div>
              )}
            </div>
          </div>
        )}
        {notes.length > 0 && (
          <ul className="grid gap-1 text-sm text-muted-foreground">
            {notes.map((n) => (
              <li key={n.code} className="flex items-start gap-2">
                <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden /> {n.message}
              </li>
            ))}
          </ul>
        )}
        {children}
      </div>
      {listening ? (
        <section className="grid content-start gap-1 rounded-2xl border p-4 text-sm" data-testid="blend-preview">
          <h3 className="text-sm font-semibold">What the Blend gets from you</h3>
          <p>Nothing: as a viewer you only listen along.</p>
        </section>
      ) : (
        <PreviewPanel preview={preview.data} loading={preview.loading} />
      )}
    </div>
  );
}
