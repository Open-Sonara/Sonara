"use client";

/**
 * Sonara Blend (Phase 42), W1: "My privacy" (`/blends/[id]/privacy`): what you share with this Blend, switch by switch,
 * with what each does and what the others see of you now; taking part without your name; since when your listening
 * counts; confirming again when the Blend asks for more than when you agreed; and your own record of every choice. It's
 * always your own: nobody else can read or change it (`GET/PUT /blends/{id}/privacy`). W3's notifications come in
 * through the `MINE` slot.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { useBlend } from "@/components/blend/blend-shell";
import { BlendsOff } from "@/components/blend/blend-parts";
import { Person } from "@/components/blend/shared/person";
import { BlendSlots } from "@/components/blend/slots/slots";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { blendsOff, retryBlends } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import { askedChanges, type BlendPrivacy, type ConsentRecord, type ConsentSwitch, completeChoices, contributes, notGiven, peopleApi, peopleKeys } from "@/lib/blend/people";
import type { BlendChoices, BlendDetail } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { formatDate, formatDateTime } from "@/lib/utils/format";
import { ConsentForm, usePreview } from "./consent-form";
import { OfflineNote, Section, useOffline } from "./parts";

const choicesOf = (p: Pick<BlendPrivacy, "sharing" | "anonymous" | "history_from">): BlendChoices => ({ sharing: p.sharing, anonymous: p.anonymous, history_from: p.history_from });

function sameChoices(a: BlendChoices, b: BlendChoices, ids: readonly string[]): boolean {
  return a.anonymous === b.anonymous && (a.history_from ?? null) === (b.history_from ?? null) && ids.every((id) => (a.sharing[id] === true) === (b.sharing[id] === true));
}

/** What the others see of you with these choices, in words. */
export function seenByOthers(choices: BlendChoices, viewer: boolean): string[] {
  if (viewer) return ["You listen along as a viewer: nothing about your music is used, and you appear only in the list of who is in the Blend."];
  const lines: string[] = [];
  if (choices.anonymous) lines.push("You appear as “Participant”, without initials or a color, wherever you’d be named. The owner and administrators don’t see your name either.");
  else if (choices.sharing.attribution === true) lines.push("Your name and initials appear beside the tracks that are there for you, and beside your votes, notes and suggestions.");
  else lines.push("You’re named in the list of who is in the Blend, but not beside tracks, votes, notes or suggestions.");
  if (!contributes(choices.sharing)) lines.push("Nothing about your music counts in the playlist now.");
  if (choices.sharing.statistics === true && choices.sharing.attribution === true && !choices.anonymous) lines.push("Your part of the playlist is shown beside your name.");
  if (choices.history_from) lines.push(`Only your listening from ${formatDate(`${choices.history_from}T12:00:00Z`)} on counts.`);
  return lines;
}

function RecordRow({ record, switches }: { record: ConsentRecord; switches: readonly ConsentSwitch[] }) {
  const on = switches.filter((s) => record.sharing[s.id] === true).map((s) => s.label);
  return (
    <li className="grid gap-0.5 px-3 py-2.5 text-sm sm:px-4" data-testid="blend-consent-record">
      <p className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{formatDateTime(record.given_at)}</span>
        {record.withdrawn_at ? <ToneBadge tone="neutral">Replaced {formatDateTime(record.withdrawn_at)}</ToneBadge> : <ToneBadge tone="good">In force</ToneBadge>}
      </p>
      <p className="text-muted-foreground">
        {on.length > 0 ? `Shared: ${on.join(", ")}.` : "Shared nothing."}
        {record.anonymous ? " Without your name." : ""}
        {record.history_from ? ` Listening from ${formatDate(`${record.history_from}T12:00:00Z`)} on.` : ""}
      </p>
    </li>
  );
}

function PrivacyForm({ blend, data }: { blend: BlendDetail; data: BlendPrivacy }) {
  const queryClient = useQueryClient();
  const options = useBlendOptions().data;
  const offline = useOffline();
  const ids = data.consent.switches.map((s) => s.id);
  const saved = choicesOf(data);
  const [choices, setChoices] = useState<BlendChoices>(saved);
  const [base, setBase] = useState(data);
  const [changed, setChanged] = useState<{ more: string[]; less: string[] } | null>(null);
  // the server's answer changed under us (saved here, or the Blend changed what it asks for): start from it unless
  // there are edits, which stay
  if (base !== data) {
    if (sameChoices(choices, choicesOf(base), ids)) setChoices(choicesOf(data));
    setBase(data);
  }
  const viewer = data.role === "viewer";
  const preview = usePreview(choices, data.consent.preview, choicesOf(data), !viewer);
  const dirty = !sameChoices(choices, saved, ids);
  const missing = notGiven(data.consent.switches, choices.sharing);

  const save = useMutation({
    mutationFn: () => peopleApi.savePrivacy(blend.id, { ...completeChoices(ids, choices), consent_version: data.consent.consent_version }),
    onSuccess: (next) => {
      queryClient.setQueryData(peopleKeys.privacy(blend.id), next);
      void queryClient.invalidateQueries({ queryKey: blendKeys.one(blend.id) });
      setChanged(null);
      toast.success(dirty ? "Saved. It counts from now on; the playlist is made again." : "Confirmed.");
    },
    onError: async (error) => {
      if (isApiError(error) && error.code === "blend_consent_required") {
        // the Blend asks for something else by now: show what, keep the edits, and let them look again
        const before = data.consent.switches;
        const fresh = await queryClient.fetchQuery({ queryKey: peopleKeys.privacy(blend.id), queryFn: () => peopleApi.privacy(blend.id) });
        setChanged(askedChanges(before, fresh.consent.switches));
        return;
      }
      toast.error(errorMessage(error, "Couldn’t save your choices."));
    },
  });

  const role = labelOf(options?.roles, data.role) ?? data.role;
  return (
    <form
      className="grid gap-5"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <Section title="Now" testId="blend-privacy-now">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Person person={data.anonymous ? { name: null, color: null } : { name: "You", you: true, color: blend.me?.color ?? null }} />
          <ToneBadge tone="neutral">{role}</ToneBadge>
          {data.in_use ? <ToneBadge tone="good">Your taste is used</ToneBadge> : <ToneBadge tone="neutral">Nothing about your taste is used</ToneBadge>}
        </div>
        <ul className="grid list-disc gap-1 pl-5 text-sm" data-testid="blend-seen-by-others">
          {seenByOthers(saved, viewer).map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
        {data.consented_at && <p className="text-xs text-muted-foreground">You chose this on {formatDateTime(data.consented_at)}.</p>}
      </Section>

      {data.consent_outdated && (
        <div className="grid gap-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm" role="status" data-testid="blend-consent-outdated">
          <p className="font-medium">This Blend asks for more than when you agreed.</p>
          <p>
            Until you look and confirm, it keeps using only what you shared before.
            {notGiven(data.consent.switches, saved.sharing).length > 0 && ` It asks for: ${notGiven(data.consent.switches, saved.sharing).map((s) => s.label.toLowerCase()).join(", ")}.`} Turn on what you agree to, leave the rest off, and confirm.
          </p>
        </div>
      )}
      {changed && (
        <div className="grid gap-1 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm" role="alert" data-testid="blend-consent-changed">
          <p className="font-medium">The Blend changed what it asks for while you were choosing. Nothing was saved.</p>
          {changed.more.length > 0 && <p>It asks for more now: {changed.more.join(", ")}.</p>}
          {changed.less.length > 0 && <p>It doesn’t ask for this anymore: {changed.less.join(", ")}.</p>}
          <p>Your choices are as you left them. Look at them again and save.</p>
        </div>
      )}
      <OfflineNote />

      {viewer ? (
        <Section title="What you share" testId="blend-privacy-viewer">
          <p className="text-sm">You joined to listen along, so nothing about your music is used, whatever your choices say. To take part with your taste, ask the owner or an administrator to change your role; then come back here to choose what you share.</p>
        </Section>
      ) : (
        <Section title="What you share" description="Each switch counts at once. Sharing less deletes what the Blend worked out from the rest; the others only see that the playlist is made again.">
          <ConsentForm switches={data.consent.switches} value={choices} onChange={setChoices} anonymity={data.consent.anonymity} notes={data.consent.notes} preview={{ data: preview.data, loading: preview.isFetching }} disabled={save.isPending}>
            {missing.length > 0 && !data.consent_outdated && (
              <p className="text-sm text-muted-foreground">
                The Blend asks for {missing.map((s) => s.label.toLowerCase()).join(", ")}, which you leave off. That’s your choice; it makes the playlist with what you share.
              </p>
            )}
          </ConsentForm>
          <div className="flex flex-wrap items-center gap-2">
            <Button type="submit" disabled={save.isPending || offline || (!dirty && !data.consent_outdated)} data-testid="blend-privacy-save">
              {save.isPending ? "Saving…" : dirty ? "Save my choices" : "Confirm my choices"}
            </Button>
            {dirty && (
              <Button type="button" variant="ghost" onClick={() => setChoices(saved)} disabled={save.isPending}>
                Undo changes
              </Button>
            )}
          </div>
        </Section>
      )}

      <Section title="Your record" description="Every choice you made in this Blend, newest first. Only you see it." testId="blend-consent-records">
        {data.records.length === 0 ? (
          <p className="text-sm text-muted-foreground">Nothing recorded.</p>
        ) : (
          <ul className="divide-y rounded-xl border bg-background">
            {data.records.map((record) => (
              <RecordRow key={`${record.given_at}-${record.version}`} record={record} switches={data.consent.switches} />
            ))}
          </ul>
        )}
      </Section>
    </form>
  );
}

export function PrivacyPage() {
  const blend = useBlend();
  const query = useQuery({ queryKey: peopleKeys.privacy(blend.id), queryFn: () => peopleApi.privacy(blend.id), retry: retryBlends, enabled: blend.me !== null });
  if (!blend.me)
    return (
      <Section title="My privacy">
        <p className="flex items-start gap-2 text-sm">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden /> You aren’t in this Blend, so nothing of yours is in it.
        </p>
      </Section>
    );
  if (query.isPending)
    return (
      <LoadingRegion label="Loading your privacy choices">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (blendsOff(query.error)) return <BlendsOff />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load your choices" onRetry={() => void query.refetch()} />;
  return (
    <div className="grid min-w-0 gap-5" data-testid="blend-privacy">
      {blend.status === "archived" || blend.status === "expired" ? (
        <p className="rounded-lg border bg-muted/40 p-3 text-sm" role="note">
          This Blend is {blend.status === "archived" ? "archived" : "over"}. You can still change what you share; it counts if the Blend is restored.
        </p>
      ) : null}
      <PrivacyForm blend={blend} data={query.data} />
      <BlendSlots kind="MINE" blend={blend} />
    </div>
  );
}
