"use client";

/**
 * Sonara Insights (Phase 43, 58.40), W5: making a card: what it shows and of what time, how it looks, the picture as the server
 * draws it, and what to do with it: download it, keep it, share it, put it on another website. Nothing is kept or shared before
 * somebody says so.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { Bookmark, Code2, Download } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { cardsApi } from "@/lib/insights/w5/api";
import { busyDelay, retryBusy } from "@/lib/insights/w5/busy";
import { achievementSubjects, askFor, blendSubjects, FIRST_CARD, sameDesign } from "@/lib/insights/w5/cards";
import { sharingKeys } from "@/lib/insights/w5/keys";
import { saveBlob } from "@/lib/insights/w5/save-file";
import type { CardAsk, CardDesign, CardKind, CardKindInfo, CardOptions, CardPreview } from "@/lib/insights/w5/types";
import { fileName } from "@/lib/insights/w5/words";
import { formatCount } from "@/lib/stats/stats";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { ShareButton } from "../share-dialog";
import { CardPictureView, useObjectUrl } from "../sharing/card-picture";
import { OutsidePeriodField } from "../sharing/fields";
import { InNoNumber } from "../sharing/notes";
import { useCardPicture } from "../sharing/use-pictures";
import { DesignFields, DesignPicker } from "./design-editor";
import { SaveDesignDialog } from "./designs";
import { EmbedDialog } from "./embed-dialog";

const PAUSE = 450;

export function useCardOptions() {
  return useQuery({ queryKey: sharingKeys.cardOptions, queryFn: cardsApi.options, staleTime: 5 * 60_000 });
}

/** Which achievement or Blend a card is about. */
function SubjectField({ about, value, onChange }: { about: "achievement" | "blend"; value: string | null | undefined; onChange: (id: string) => void }) {
  const subjects = useQuery({ queryKey: [...sharingKeys.cardOptions, about], queryFn: about === "blend" ? blendSubjects : achievementSubjects, staleTime: 60_000 });
  const label = about === "blend" ? "Blend" : "Achievement";
  if (subjects.isError) return <ErrorState error={subjects.error} title={`Couldn’t load your ${about === "blend" ? "Blends" : "achievements"}`} onRetry={() => void subjects.refetch()} />;
  if (subjects.data?.length === 0) return <p className="text-sm text-muted-foreground">{about === "blend" ? "You aren’t in a Blend." : "You have no achievements yet, or they’re turned off in Insights’ settings."}</p>;
  return (
    <FormField label={label}>
      {(c) => <SelectField {...c} value={value ?? ""} onValueChange={onChange} options={(subjects.data ?? []).map((s) => ({ value: s.id, label: s.detail ? `${s.label}, ${s.detail}` : s.label }))} placeholder={subjects.isPending ? "Loading…" : `Choose ${about === "blend" ? "a Blend" : "an achievement"}`} disabled={subjects.isPending} />}
    </FormField>
  );
}

function AskFields({ ask, onChange, kinds }: { ask: CardAsk; onChange: (ask: CardAsk) => void; kinds: readonly CardKindInfo[] }) {
  const info = kinds.find((k) => k.key === ask.kind);
  const set = (changes: Partial<CardAsk>) => onChange({ ...ask, ...changes });
  const byPlays = info?.ranking || ask.kind === "favorite_track" || ask.kind === "favorite_artist";
  return (
    <div className="grid gap-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="What it shows" hint={info?.description}>
          {(c) => <SelectField {...c} value={ask.kind} onValueChange={(kind: CardKind) => set({ kind, subject_id: null })} options={kinds.map((k) => ({ value: k.key, label: k.label }))} />}
        </FormField>
        {info?.about !== "achievement" && <OutsidePeriodField value={ask.period ?? null} onChange={(period) => period && set({ period })} />}
        {info?.about && <SubjectField about={info.about} value={ask.subject_id} onChange={(subject_id) => set({ subject_id })} />}
        {info?.ranking && <FormField label="How many">{(c) => <SelectField {...c} value={String(ask.limit ?? 5)} onValueChange={(v) => set({ limit: Number(v) })} options={[1, 3, 5, 10].map((n) => ({ value: String(n), label: String(n) }))} />}</FormField>}
        {byPlays && (
          <FormField label="Goes by">
            {(c) => (
              <SelectField
                {...c}
                value={ask.unit ?? "plays"}
                onValueChange={(unit) => set({ unit })}
                options={[
                  { value: "plays" as const, label: "Plays" },
                  { value: "listened_ms" as const, label: "Listening time" },
                ]}
              />
            )}
          </FormField>
        )}
      </div>
      {!info?.about && (
        <div className="divide-y border-y">
          <SwitchRow title="Leave out what you hide from others" description="Private sessions, hidden artists and playlists. Off: the card is only for you and can’t be shared." control={(c) => <Switch {...c} checked={ask.hide !== false} onCheckedChange={(hide) => set({ hide })} />} />
          <SwitchRow title="Count imported history" description="Also what you listened to elsewhere and imported." control={(c) => <Switch {...c} checked={ask.include_imported === true} onCheckedChange={(include_imported) => set({ include_imported })} />} />
        </div>
      )}
    </div>
  );
}

/** What the numbers on the card rest on. */
function Basis({ preview }: { preview: CardPreview }) {
  const { plays, coverage, imported_plays, estimated } = preview.basis;
  const said = [
    plays !== null && `Counted from ${formatCount(plays)} ${plays === 1 ? "play" : "plays"}${imported_plays ? `, ${formatCount(imported_plays)} of them imported` : ""}.`,
    coverage !== null && coverage < 1 && `Known for ${coverage > 0 && coverage < 0.01 ? "under 1" : Math.floor(coverage * 100)}% of them.`,
    estimated && "Some of it is estimated.",
  ].filter(Boolean);
  return said.length > 0 ? <p className="text-xs text-pretty text-muted-foreground">{said.join(" ")}</p> : null;
}

export function Notes({ notes }: { notes: readonly string[] }) {
  if (notes.length === 0) return null;
  return (
    <ul className="grid gap-1 rounded-lg border bg-muted/40 p-3 text-sm" data-testid="card-notes" aria-label="About this picture">
      {notes.map((n) => (
        <li key={n} className="text-pretty">
          {n}
        </li>
      ))}
    </ul>
  );
}

export function DownloadMenu({ onPick, disabled, children = "Download" }: { onPick: (image: "png" | "svg") => void; disabled?: boolean; children?: ReactNode }) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" disabled={disabled} data-testid="card-download">
          <Download aria-hidden /> {children}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        <DropdownMenuItem onSelect={() => onPick("png")}>PNG, a picture for every app</DropdownMenuItem>
        <DropdownMenuItem onSelect={() => onPick("svg")}>SVG, sharp in every size</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** The card in front of somebody, and what they can do with it. */
function Result({ ask, design, info, preview, isDrawing }: { ask: CardAsk; design: CardDesign; info: CardKindInfo | undefined; preview: UseQueryResult<CardPreview, unknown>; isDrawing: boolean }) {
  const queryClient = useQueryClient();
  const canMake = useInsightsStatus().data?.can_create === true;
  const [embedding, setEmbedding] = useState(false);
  const look = preview.data?.design ?? null;
  // The picture is drawn with the colors that can be read, and only once the preview is the one for this card.
  const picture = useCardPicture(look && !preview.isPlaceholderData ? { card: ask, design: look } : null, Boolean(preview.data?.content));
  const src = useObjectUrl(picture.data?.blob);
  const keep = useMutation({
    mutationFn: () => cardsApi.keep(ask, look),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sharingKeys.cards });
      toast.success("Kept. It stays as it is now.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t keep the card.")),
  });
  const download = useMutation({
    mutationFn: async (image: "png" | "svg") => {
      const file = image === "png" && picture.data && !picture.isPlaceholderData ? picture.data : await cardsApi.picture(ask, look, image);
      saveBlob(file.blob, fileName(`${preview.data?.content?.heading ?? "card"} ${preview.data?.content?.period ?? ""}`, image));
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t download the card.")),
  });

  if (info?.about && !ask.subject_id) return <p className="rounded-xl border border-dashed px-4 py-10 text-center text-sm text-muted-foreground">Choose {info?.about === "blend" ? "a Blend" : "an achievement"} to see the card.</p>;
  if (preview.isPending)
    return (
      <div role="status" aria-label="Drawing the card">
        <Skeleton className="aspect-square w-full max-w-md rounded-xl" aria-hidden />
      </div>
    );
  if (preview.isError) return <ErrorState error={preview.error} title="Couldn’t make the card" onRetry={() => void preview.refetch()} />;
  const { content, message } = preview.data;
  if (!content)
    return (
      <div className="grid gap-1 rounded-xl border border-dashed px-4 py-10 text-center text-sm" data-testid="card-empty">
        <p className="font-medium">There’s no card for this</p>
        <p className="text-pretty text-muted-foreground">{message} Choose a longer time or something else to show.</p>
      </div>
    );
  const busy = isDrawing || preview.isFetching || picture.isFetching;
  const outside = info?.outside !== false;
  const target = { kind: "card", name: [content.heading, content.period].filter(Boolean).join(", "), card: ask, design: look } as const;
  const often = isApiError(picture.error) && picture.error.status === 429;
  return (
    <div className="grid min-w-0 content-start gap-4">
      <CardPictureView src={src} content={content} pictures={preview.data.pictures} design={preview.data.design} busy={busy} problem={picture.isError ? (often ? "That was a lot of pictures in one minute. The next one can be drawn in a moment." : errorMessage(picture.error, "Couldn’t draw it.")) : undefined} />
      <p className="sr-only" role="status">
        {busy ? "Drawing the card" : "The card is drawn"}
      </p>
      <Basis preview={preview.data} />
      <Notes notes={preview.data.notes} />
      <div className="flex flex-wrap gap-2">
        <DownloadMenu onPick={(image) => download.mutate(image)} disabled={busy || download.isPending} />
        {canMake && (
          <Button variant="outline" onClick={() => keep.mutate()} disabled={busy || keep.isPending} data-testid="card-keep">
            <Bookmark aria-hidden /> {keep.isPending ? "Keeping…" : "Keep it"}
          </Button>
        )}
        {outside && <ShareButton target={target} />}
        {canMake && outside && ask.kind !== "achievement" && (
          <Button variant="outline" onClick={() => setEmbedding(true)} data-testid="card-embed">
            <Code2 aria-hidden /> Put on a website
          </Button>
        )}
      </div>
      {!outside && <p className="text-sm text-pretty text-muted-foreground">{info?.about === "blend" ? "A Blend’s card is only for you: the other people in it didn’t agree to it being shown." : "This card is only for you."}</p>}
      {ask.hide !== false ? <InNoNumber hidden={preview.data.hidden} /> : <p className="text-sm text-pretty text-muted-foreground">This card counts what you hide from others. Whatever you share is counted without it.</p>}
      {embedding && <EmbedDialog card={ask} design={look ?? design} name={target.name} onClose={() => setEmbedding(false)} />}
    </div>
  );
}

function Maker({ options, start }: { options: CardOptions; start: CardAsk }) {
  const usual = options.designs.find((d) => d.is_default) ?? options.designs[0];
  const [ask, setAsk] = useState<CardAsk>(() => ({ ...start, subject_id: start.subject_id ?? null }));
  const [design, setDesign] = useState<CardDesign>(usual.design);
  const [changing, setChanging] = useState(false);
  const [saving, setSaving] = useState(false);
  const details = useRef<HTMLButtonElement>(null);
  const canMake = useInsightsStatus().data?.can_create === true;
  const info = options.kinds.find((k) => k.key === ask.kind);
  const wanted = { ask: askFor(ask, info), design };
  const settled = useDebouncedValue(wanted, PAUSE);
  const isDrawing = JSON.stringify(settled) !== JSON.stringify(wanted);
  const complete = !info?.about || Boolean(settled.ask.subject_id);
  const preview = useQuery({
    queryKey: sharingKeys.cardPreview(settled.ask, settled.design),
    queryFn: ({ signal }) => cardsApi.preview(settled.ask, settled.design, signal),
    enabled: complete,
    retry: retryBusy,
    retryDelay: busyDelay,
    placeholderData: keepPreviousData,
    staleTime: 60_000,
  });
  // Which colors were moved is only known for the answer about this very design.
  const drawn = isDrawing || preview.isPlaceholderData ? null : (preview.data ?? null);
  const changed = drawn?.changed ?? [];
  const saved = options.designs.some((d) => sameDesign(d.design, design));
  return (
    <div className="@container min-w-0">
      <div className="grid min-w-0 grid-cols-1 gap-8 @2xl:grid-cols-[minmax(0,1fr)_19rem] @4xl:grid-cols-[minmax(0,1fr)_24rem]">
        <div className="grid min-w-0 content-start gap-8">
          <section className="grid gap-4" aria-labelledby="card-what">
            <h3 id="card-what" className="text-base font-semibold">
              What it says
            </h3>
            <AskFields ask={ask} onChange={setAsk} kinds={options.kinds} />
          </section>
          <section className="grid gap-4" aria-labelledby="card-look">
            <h3 id="card-look" className="text-base font-semibold">
              How it looks
            </h3>
            <DesignPicker designs={options.designs} value={design} onChoose={(d) => setDesign(d.design)} />
            <div className="flex flex-wrap gap-2">
              <Button ref={details} variant="outline" size="sm" aria-expanded={changing} onClick={() => setChanging((c) => !c)} data-testid="design-change">
                {changing ? "Hide the details" : "Change size, colors and layout"}
              </Button>
              {canMake && !saved && (
                <Button variant="outline" size="sm" onClick={() => setSaving(true)} data-testid="design-save">
                  Save as my design
                </Button>
              )}
            </div>
            {changing && <DesignFields value={design} onChange={setDesign} changed={changed} drawn={drawn?.design ?? null} />}
          </section>
        </div>
        <section className="min-w-0 @2xl:sticky @2xl:top-6 @2xl:self-start" aria-label="The card">
          <Result ask={settled.ask} design={settled.design} info={info} preview={preview} isDrawing={isDrawing} />
        </section>
      </div>
      {saving && <SaveDesignDialog design={drawn && changed.length > 0 ? drawn.design : design} onClose={() => setSaving(false)} onSaved={(d) => setDesign(d.design)} instead={() => details.current} />}
    </div>
  );
}

/** `start`: what an address asked for. */
export function CardMaker({ start = FIRST_CARD }: { start?: CardAsk }) {
  const options = useCardOptions();
  if (options.isPending)
    return (
      <LoadingRegion label="Loading cards">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (options.isError) return <ErrorState error={options.error} title="Couldn’t load cards" onRetry={() => void options.refetch()} />;
  return <Maker options={options.data} start={start} />;
}
