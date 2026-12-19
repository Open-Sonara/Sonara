"use client";

/**
 * Sonara Insights (Phase 43, 58.10): `/insights/taste`: what the music somebody plays is like, trait by trait, each as a
 * sentence with its number, what it rests on and for how many plays it is known. It can start over from a day; the history
 * stays as it is.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RotateCcw } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/errors";
import { useGuestDemo } from "@/lib/auth/use-demo";
import { retryInsights } from "@/lib/insights/api";
import { formatValue } from "@/lib/insights/chart";
import { insightsKeys } from "@/lib/insights/keys";
import { isDay } from "@/lib/insights/period";
import type { Period } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { playedKeys, tasteApi } from "@/lib/insights/w2/api";
import { unknownTraits } from "@/lib/insights/w2/taste";
import type { Evidence, TasteProfile, Trait } from "@/lib/insights/w2/types";
import { coverageText, daysText, plural, said, spanName, UNKNOWN } from "@/lib/insights/w2/words";
import { useOpener } from "@/components/ui/use-focus-return";
import { formatDay, formatListening } from "@/lib/stats/stats";
import { ExportButton } from "../export-dialog";
import { useInsightsView, type ViewDefaults } from "../use-view";
import { BehindNumbers, Explained, Lead, NoPlays, Notes, Opens, PageBody, Part, useBehind } from "../w2/parts";
import { SoundtrackMenu } from "../w2/soundtrack-menu";
import { NotSaid, TasteFrame } from "./frame";

const DEFAULTS: ViewDefaults = { period: { preset: "last_365" } };

export function TasteProfilePage() {
  const view = useInsightsView("listening", DEFAULTS);
  const create = useInsightsStatus().data?.can_create ?? false;
  const { period } = view;
  const query = useQuery({ queryKey: playedKeys.tastePart("profile", { period }), queryFn: () => tasteApi.profile({ period }), staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  const data = query.data;
  // What is behind a number is asked for the days the number is about, so not for those before it started over.
  const days: Period = data?.since && data.from_day > data.period.from ? { from: data.from_day, to: data.period.end } : period;
  return (
    <TasteFrame
      current="profile"
      description="What the music you play is like."
      view={view}
      compare={false}
      actions={
        data && data.plays > 0 ? (
          <>
            {data.time_machine && <SoundtrackMenu period={days} />}
            <ExportButton size="sm" variant="outline" canCreate={create} ask={{ kind: "taste", period }} name={`Taste, ${spanName(data.period)}`} />
          </>
        ) : null
      }
    >
      <PageBody query={query} title="your taste">
        {(profile) => (
          <BehindNumbers period={days}>
            <Body data={profile} />
          </BehindNumbers>
        )}
      </PageBody>
    </TasteFrame>
  );
}

function Body({ data }: { data: TasteProfile }) {
  const known = data.traits.filter((t) => t.enough_data);
  const unknown = unknownTraits(data.traits);
  if (data.plays === 0)
    return (
      <>
        {data.since ? <Lead testId="taste-lead">You played nothing in these days.</Lead> : <NoPlays period={data.period} />}
        <StartOver data={data} />
      </>
    );
  return (
    <>
      <div className="grid gap-2">
        <Lead testId="taste-lead">
          {`${plural(data.plays, "play")} of ${plural(data.recordings, "recording")} between ${formatDay(data.from_day)} and ${formatDay(data.period.end)}, ${formatListening(data.listened_ms)} in all.`}
        </Lead>
        <p className="text-sm text-muted-foreground" data-testid="taste-note">
          {data.note}
        </p>
      </div>
      {known.length > 0 && (
        <ul className="@container grid min-w-0 rounded-2xl border bg-card px-4 md:px-5" aria-label="What you play is like" data-testid="taste-traits">
          {known.map((t) => (
            <TraitRow key={t.key} trait={t} />
          ))}
        </ul>
      )}
      {unknown.length > 0 && (
        <Part title="Not enough to say yet" testId="taste-unknown">
          <dl className="grid gap-2 text-sm">
            {unknown.map((u) => (
              <div key={u.reason}>
                <dt className="inline font-medium">{u.labels}: </dt>
                <dd className="inline text-muted-foreground">{u.reason}</dd>
              </div>
            ))}
          </dl>
        </Part>
      )}
      <NotSaid items={data.not_measured} />
      <StartOver data={data} />
      <Notes warnings={data.warnings} />
    </>
  );
}

function TraitRow({ trait }: { trait: Trait }) {
  const behind = useBehind();
  const c = trait.coverage;
  const value = trait.value === null ? UNKNOWN : formatValue(trait.value, trait.unit);
  const notes = [trait.basis === "estimated" && "Estimated from the sound of the files.", c.known < c.total && `${coverageText(c)}.`].filter(Boolean).join(" ");
  return (
    <li className="grid min-w-0 gap-x-6 gap-y-1 grid-cols-[minmax(0,1fr)_auto] border-b py-4 last:border-b-0 @xl:grid-cols-[11rem_minmax(0,1fr)_auto]" data-testid={`trait-${trait.key}`}>
      <h3 className="min-w-0 self-start text-sm leading-6 break-words text-muted-foreground">
        <Explained label={trait.label} term={trait.definition} />
      </h3>
      <p className="self-start text-right text-lg leading-6 font-semibold tabular-nums @xl:col-start-3 @xl:row-start-1">
        <Opens label={`${trait.label}, ${value}: show what is behind it`} onOpen={trait.drill ? () => behind.drill(trait.label, trait.drill!) : null}>
          {value}
        </Opens>
      </p>
      <div className="col-span-2 grid min-w-0 gap-1.5 @xl:col-span-1 @xl:col-start-2 @xl:row-start-1">
        <p className="font-medium text-pretty break-words">{said(trait.sentence)}</p>
        {trait.evidence.length > 0 && (
          <ul className="flex flex-wrap gap-x-4 text-sm leading-6 text-muted-foreground" aria-label={`What “${trait.label}” rests on`}>
            {trait.evidence.map((e) => (
              <li key={`${e.key}-${e.id ?? e.label}`} className="min-w-0 break-words">
                <EvidenceText evidence={e} onOpen={e.drill ? () => behind.drill(e.label, e.drill!, trait.label) : null} />
              </li>
            ))}
          </ul>
        )}
        {notes && <p className="text-xs text-muted-foreground">{notes}</p>}
      </div>
    </li>
  );
}

function EvidenceText({ evidence, onOpen }: { evidence: Evidence; onOpen: (() => void) | null }) {
  const value = evidence.value === null ? "not known" : typeof evidence.value === "string" ? evidence.value : formatValue(evidence.value, evidence.unit, { noun: false });
  return (
    <Opens label={`${evidence.label}, ${value}: show what is behind it`} onOpen={onOpen}>
      <bdi>{evidence.label}</bdi> <span className="text-foreground tabular-nums">{value}</span>
    </Opens>
  );
}

// --- starting over -------------------------------------------------------------------------------------------------------------

function StartOver({ data }: { data: TasteProfile }) {
  const client = useQueryClient();
  const guest = useGuestDemo();
  const [asking, setAsking] = useState(false);
  const changed = () => {
    void client.invalidateQueries({ queryKey: playedKeys.taste });
    void client.invalidateQueries({ queryKey: insightsKeys.preferences });
  };
  const undo = useMutation({
    mutationFn: tasteApi.undoReset,
    onSuccess: () => {
      changed();
      toast.success("All your plays count again.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change it.")),
  });
  return (
    <Part
      title="Start over"
      description={data.since ? `This page only looks at plays from ${formatDay(data.since)} on. Earlier ones are still in your history and in every other number.` : "Let this page look only at what you play from a day on. Nothing is deleted: your history and every other number stay as they are."}
      testId="taste-start-over"
    >
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" disabled={Boolean(guest)} onClick={() => setAsking(true)}>
          <RotateCcw aria-hidden /> {data.since ? "Choose another day" : "Start over"}
        </Button>
        {data.since && (
          <Button variant="outline" size="sm" disabled={undo.isPending || Boolean(guest)} onClick={() => undo.mutate()}>
            Look at all plays again
          </Button>
        )}
      </div>
      {guest && <p className="text-xs text-muted-foreground">Guests of the demo can’t change this.</p>}
      {asking && <StartOverDialog since={data.since} onClose={() => setAsking(false)} onDone={changed} />}
    </Part>
  );
}

function StartOverDialog({ since, onClose, onDone }: { since: string | null; onClose: () => void; onDone: () => void }) {
  const today = useInsightsStatus().data?.today ?? "";
  const back = useOpener();
  const form = useId();
  const [day, setDay] = useState(since ?? today);
  const [tried, setTried] = useState(false);
  const problem = !isDay(day) ? "Choose a day." : today && day > today ? "Choose a day that isn’t in the future." : null;
  const save = useMutation({
    mutationFn: () => tasteApi.reset(day),
    onSuccess: () => {
      onDone();
      toast.success(day === today ? "Your taste starts over today." : `Your taste is read from ${daysText(day, null)} on.`);
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change it.")),
  });
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md" onCloseAutoFocus={back}>
        <DialogHeader>
          <DialogTitle>Start over</DialogTitle>
          <DialogDescription>This page then only looks at plays from that day on. It takes 20 plays before it says something. You can undo it at any time.</DialogDescription>
        </DialogHeader>
        <form
          id={form}
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            e.stopPropagation();
            setTried(true);
            if (!problem) save.mutate();
          }}
        >
          <FormField label="From this day on" error={tried ? problem : null}>
            {(c) => <Input {...c} type="date" value={day} max={today || undefined} onChange={(e) => setDay(e.target.value)} />}
          </FormField>
        </form>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" form={form} disabled={save.isPending}>
            Start over
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
