"use client";

/**
 * Sonara Insights (Phase 43), W5: "Choose plays to delete" in Settings → Privacy. Days, music, devices, apps, sources and
 * sessions narrow the choice; what would go is counted while it's made (`GET /me/history/preview`) and confirmed by its
 * number (`DELETE /me/history?…&confirm=`). Works while Insights is off. Other pages open it with plays already chosen
 * (`deletePlaysHref`).
 */
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, Trash2 } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/auth-provider";
import { retryInsights } from "@/lib/insights/api";
import {
  anythingGoes,
  askedPlays,
  CHOICE_KINDS,
  type ChoiceKind,
  choiceInAddress,
  CHOOSE_PLAYS,
  daysText,
  deletingApi,
  deletingKeys,
  goneFacts,
  goneText,
  type HistoryDeletion,
  NO_CHOICE,
  type PlayChoice,
  playsDeleted,
  type PlaySelection,
} from "@/lib/insights/w5/deleting";
import { useChoiceNames, useInsightsOn, usePlayerOptions, useSourceOptions } from "@/lib/insights/w5/use-choices";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { errorReason, isConflict } from "@/lib/vault/protected-action";
import { cn } from "@/lib/utils";
import { ChoiceFields } from "./choice-fields";
import { DeletionDialog } from "./deletion-dialog";
import { AlsoGoes, WhatStays, WRAPS } from "./told";

const ALSO = "Also goes, or is made again without these plays";
const LABELS: Record<ChoiceKind, string> = { artists: "Artists", albums: "Albums", tracks: "Songs", devices: "Devices", clients: "Apps", sources: "Came from", sessions: "Listening sessions" };

const listed = (names: string[]) => (names.length > 8 ? `${names.slice(0, 8).join(", ")} and ${names.length - 8} more` : names.join(", "));

function timeText({ exact, from, to }: PlayChoice): string | null {
  if (!from && !to) return null;
  const write = (text: string) => (exact ? `${daysText(text.slice(0, 10), text.slice(0, 10))}, ${text.slice(11)}` : daysText(text, text));
  if (from && to) return !exact && from === to ? write(from) : `${write(from)} ${exact ? "until" : "to"} ${write(to)}`;
  return from ? `From ${write(from)} on` : `Until ${write(to)}`;
}

function Preview({ found, busy, onDelete }: { found: HistoryDeletion; busy: boolean; onDelete: () => void }) {
  const some = anythingGoes(found);
  return (
    <div className={cn("grid min-w-0 gap-4 transition-opacity", busy && "opacity-60")} aria-busy={busy} data-testid="deletion-preview">
      <div className="grid gap-1" role="status">
        <p className="text-lg font-semibold tracking-tight tabular-nums">{some ? `${goneText(found)} would go` : "None of your plays match this"}</p>
        {goneFacts(found).map((fact) => (
          <p key={fact} className="text-sm text-pretty text-muted-foreground">
            {fact}
          </p>
        ))}
      </div>
      <div className="grid gap-3 text-sm empty:hidden">
        <AlsoGoes title={ALSO} also={found.also} />
        <WhatStays stays={found.stays} {...(some ? { backups: found.backups, downloaded: found.downloaded_files } : {})} />
      </div>
      {some && (
        <div>
          <Button variant="outline" className={cn(WRAPS, "text-destructive hover:text-destructive")} disabled={busy} onClick={onDelete} data-testid="delete-chosen">
            <Trash2 aria-hidden /> Delete {goneText(found)}
          </Button>
        </div>
      )}
    </div>
  );
}

function Chooser({ initial, timeZone }: { initial: PlayChoice; timeZone: string }) {
  const queryClient = useQueryClient();
  const [choice, setChoice] = useState(initial);
  const [done, setDone] = useState<HistoryDeletion | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [changed, setChanged] = useState(false);
  const outcome = useRef<HTMLDivElement>(null);
  const on = useInsightsOn();
  const players = usePlayerOptions(on, true);
  const sources = useSourceOptions();
  const nameOf = useChoiceNames(choice, timeZone, players, sources);

  const { selection, problems } = askedPlays(choice, timeZone);
  const asked = selection && JSON.stringify(selection);
  const settled = useDebouncedValue(asked, 400);
  const counted = settled === null ? null : (JSON.parse(settled) as PlaySelection);
  const preview = useQuery({
    queryKey: deletingKeys.preview(counted),
    queryFn: ({ signal }) => deletingApi.preview(counted!, signal),
    enabled: counted !== null && settled === asked,
    // Never an answer from before: it is counted when it's asked for.
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
    placeholderData: keepPreviousData,
    retry: retryInsights,
  });
  const found = preview.data;
  // A session that isn't there any more, or whose single plays aren't kept: the server says which.
  const lost = isApiError(preview.error) && preview.error.status === 404 ? preview.error.message : null;
  const busy = settled !== asked || preview.isPlaceholderData || preview.isFetching;
  const change = (changes: Partial<PlayChoice>) => {
    setChoice({ ...choice, ...changes });
    setDone(null);
  };
  const lines = [{ label: "When", text: timeText(choice) }, ...CHOICE_KINDS.map((kind) => ({ label: LABELS[kind], text: listed(choice[kind].map((id) => nameOf(kind, id))) }))].filter((l) => l.text);

  return (
    <div className="grid min-w-0 gap-6">
      <ChoiceFields choice={choice} problems={problems} timeZone={timeZone} nameOf={nameOf} players={players} sources={sources} sessions={on} onChange={change} />
      <div ref={outcome} tabIndex={-1} className="min-w-0 rounded-xl border bg-muted/30 p-4 outline-none focus-visible:ring-2 focus-visible:ring-ring" data-testid="deletion-outcome">
        {asked === null ? (
          <p className="text-sm text-pretty text-muted-foreground" role="status">
            {done ? `${goneText(done)} deleted.` : Object.keys(problems).length > 0 ? "What would go is counted once the days are right." : "Choose something above to see what would go."}
          </p>
        ) : lost && !busy ? (
          <p className="text-sm text-pretty" role="status">
            {lost} Take the session out of your choice{errorReason(preview.error) === "summarized" ? ", or choose the day it was on instead" : ""}.
          </p>
        ) : preview.isError && !busy ? (
          <ErrorState error={preview.error} title="Couldn’t count what would go" onRetry={() => void preview.refetch()} />
        ) : found ? (
          <Preview found={found} busy={busy} onDelete={() => setConfirming(true)} />
        ) : (
          <LoadingRegion label="Counting what would go">
            <ListSkeleton rows={2} />
          </LoadingRegion>
        )}
      </div>
      {confirming && found && selection && (
        <DeletionDialog
          testId="delete-chosen-dialog"
          title={`Delete ${goneText(found)}?`}
          description={`${found.events + found.imported_totals === 1 ? "It leaves" : "They leave"} your listening history and everything counted from it. This can’t be undone.`}
          confirmLabel={`Delete ${goneText(found)}`}
          waiting={busy}
          send={(options) => deletingApi.remove(selection, found.events, options)}
          onRefused={async (error) => {
            if (!isConflict(error, "changed")) return null;
            await preview.refetch();
            setChanged(true);
            return "There are more plays now than you were shown. This is what would go.";
          }}
          onDone={(gone) => {
            playsDeleted(queryClient);
            setDone(gone);
            setChoice(NO_CHOICE);
            toast.success(`${goneText(gone)} deleted`);
          }}
          onClose={() => {
            setConfirming(false);
            setChanged(false);
          }}
          focusInstead={() => outcome.current}
        >
          <dl className="grid gap-1">
            {lines.map((l) => (
              <div key={l.label} className="flex min-w-0 flex-wrap gap-x-2">
                <dt className="text-muted-foreground">{l.label}:</dt>
                <dd className="min-w-0 break-words" dir="auto">
                  {l.text}
                </dd>
              </div>
            ))}
          </dl>
          <AlsoGoes title={ALSO} also={found.also} />
          {changed && <WhatStays stays={found.stays} />}
        </DeletionDialog>
      )}
    </div>
  );
}

export function ChoosePlays() {
  const address = useSearchParams();
  const timeZone = useAuth().preferences?.timezone ?? "UTC";
  const given = choiceInAddress(address, timeZone);
  const key = JSON.stringify(given);
  const [open, setOpen] = useState(() => given !== null || (typeof window !== "undefined" && window.location.hash === `#${CHOOSE_PLAYS}`));
  const [shown, setShown] = useState(key);
  if (shown !== key) {
    setShown(key);
    if (given) setOpen(true);
  }
  const id = useId();
  return (
    <SettingsSection
      id={CHOOSE_PLAYS}
      title="Choose plays to delete"
      description="Certain days, an artist, a device. You see what would go before anything does. Whatever you choose narrows it: an artist and a device means that artist on that device."
    >
      <div>
        <Button variant="outline" className={WRAPS} aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)} data-testid="choose-plays-open">
          Choose plays <ChevronDown className={cn("transition-transform motion-reduce:transition-none", open && "rotate-180")} aria-hidden />
        </Button>
      </div>
      <div id={id} hidden={!open} className="min-w-0">
        {open && <Chooser key={key} initial={given ?? NO_CHOICE} timeZone={timeZone} />}
      </div>
    </SettingsSection>
  );
}
