"use client";

/**
 * Sonara Blend (Phase 42), W1: deciding about an invitation, for a link (`/blends/join/[token]`) and for one addressed to
 * you (`/blends/invitations`): who proposes what, the rules, the switches the Blend asks for beside your own choice, a
 * preview of your own music as the others would get it, staying anonymous, "only from today on", joining as a viewer, and
 * declining. Nothing is sent before "Join" (the preview stores nothing). When the Blend asked for something else
 * meanwhile (409 `blend_consent_required`) the page says what changed, keeps your choices and asks again.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { Person } from "@/components/blend/shared/person";
import { BlendCover } from "@/components/blend/blend-parts";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { blendKeys } from "@/lib/blend/keys";
import { blendHref } from "@/lib/blend/nav";
import { askedChanges, type BlendOffer, completeChoices, joinProblem, peopleApi } from "@/lib/blend/people";
import type { BlendChoices } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { formatDateTime } from "@/lib/utils/format";
import { ConsentForm, usePreview } from "./consent-form";
import { OfflineNote, useOffline } from "./parts";

const count = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;

/** What the Blend is and how it makes its playlist, before you share anything. */
export function InvitationSummary({ offer }: { offer: Pick<BlendOffer, "blend" | "invitation"> }) {
  const options = useBlendOptions().data;
  const { blend, invitation } = offer;
  const rules = blend.rules;
  const role = invitation ? labelOf(options?.roles, invitation.role) : null;
  const others = blend.participants - blend.people.length;
  const facts: [string, string | null][] = [
    ["Type", labelOf(options?.types, blend.type)],
    ["Mode", labelOf(options?.modes, rules.mode)],
    ["How people count", labelOf(options?.weightings, rules.weighting)],
    ["Length", `${rules.length.value.toLocaleString("en-US")} ${rules.length.unit}`],
    ["Familiar or new", rules.familiarity >= 70 ? "Mostly music someone knows" : rules.familiarity <= 30 ? "Mostly music that’s new" : "A mix of known and new music"],
    ["Who can play the tracks", labelOf(options?.availability, rules.availability)],
    ["New playlist", labelOf(options?.cadences, rules.cadence)],
    ["Votes", rules.voting.enabled ? labelOf(options?.veto_rules, rules.voting.rule) : "Off"],
  ];
  return (
    <div className="grid min-w-0 gap-4" data-testid="blend-invitation-summary">
      <div className="flex min-w-0 items-start gap-4">
        <BlendCover blend={{ artwork_url: blend.artwork_url, cover_urls: [] }} className="size-16 sm:size-20" />
        <div className="grid min-w-0 gap-1">
          <h2 className="text-xl font-semibold tracking-tight break-words">{blend.name}</h2>
          {invitation?.from && (
            <p className="flex flex-wrap items-center gap-1.5 text-sm text-muted-foreground">
              <Person person={invitation.from} /> invites you{role ? ` as ${role.toLowerCase()}` : ""}.
            </p>
          )}
          {invitation?.expires_at && <p className="text-xs text-muted-foreground">The invitation works until {formatDateTime(invitation.expires_at)}.</p>}
        </div>
      </div>
      {invitation?.message && (
        <blockquote className="border-l-2 pl-3 text-sm text-pretty whitespace-pre-line break-words">
          {invitation.message}
        </blockquote>
      )}
      {blend.description && <p className="max-w-2xl text-sm text-pretty whitespace-pre-line break-words">{blend.description}</p>}
      <p className="text-sm">
        {count(blend.participants, "participant")}
        {blend.people.length > 0 && `: ${blend.people.join(", ")}${others > 0 ? ` and ${count(others, "more")}` : ""}`}
        {blend.viewers > 0 && `, ${count(blend.viewers, "viewer")}`}. There’s room for {count(blend.capacity, "participant")}.
      </p>
      <dl className="grid max-w-2xl grid-cols-1 gap-3 sm:grid-cols-2">
        {facts
          .filter(([, v]) => v)
          .map(([term, value]) => (
            <div key={term} className="grid gap-0.5">
              <dt className="text-xs text-muted-foreground">{term}</dt>
              <dd className="text-sm font-medium">{value}</dd>
            </div>
          ))}
      </dl>
      <ul className="grid gap-1 text-sm text-muted-foreground">
        {rules.explicit === "clean_only" && <li>Only clean music.</li>}
        {rules.external_discoveries && <li>It also looks for music outside the library, sending artist and genre names to the configured music services.</li>}
        {rules.extensions > 0 && <li>{count(rules.extensions, "module extension")} of this server help make it, only with the taste of people who allow modules.</li>}
        {blend.expires_at && <li>It ends on {formatDateTime(blend.expires_at)}.</li>}
      </ul>
    </div>
  );
}

export interface JoinFlowProps {
  offer: BlendOffer;
  /** The link's token (left out: the invitation addressed to you). */
  token?: string;
  /** Fetch the offer again (after the Blend asked for something else); resolves with the new one. */
  reload: () => Promise<BlendOffer | undefined>;
  /** Called after declining. */
  onDeclined?: () => void;
  /** "Not now": back to where the person came from. */
  cancel?: ReactNode;
}

export function JoinFlow({ offer, token, reload, onDeclined, cancel }: JoinFlowProps) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const offline = useOffline();
  const ids = offer.consent.switches.map((s) => s.id);
  const [choices, setChoices] = useState<BlendChoices>(() => completeChoices(ids, offer.consent.suggested));
  const [viewer, setViewer] = useState(offer.invitation?.role === "viewer");
  const [changed, setChanged] = useState<{ more: string[]; less: string[] } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [declining, setDeclining] = useState(false);
  const preview = usePreview(choices, offer.consent.preview, offer.consent.suggested, !viewer);
  const blendId = offer.blend.id;

  const join = useMutation({
    mutationFn: () => peopleApi.join(blendId, { consent_version: offer.consent.consent_version, choices: completeChoices(ids, choices), token, viewer }),
    onSuccess: (blend) => {
      queryClient.setQueryData(blendKeys.detail(blend.id), blend);
      void queryClient.invalidateQueries({ queryKey: blendKeys.list });
      void queryClient.invalidateQueries({ queryKey: blendKeys.invitations });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success(`You joined “${blend.name}”.`);
      router.push(blendHref(blend.id));
    },
    onError: async (error) => {
      if (isApiError(error) && error.code === "blend_consent_required") {
        const before = offer.consent.switches;
        const next = await reload();
        if (next) setChanged(askedChanges(before, next.consent.switches));
        setProblem(null);
        return;
      }
      if (isApiError(error) && error.status === 409 && error.code === "conflict") {
        router.push(blendHref(blendId));
        return;
      }
      setProblem(joinProblem(error) ?? errorMessage(error, "Couldn’t join the Blend."));
    },
  });

  const decline = async () => {
    if (!offer.invitation?.id) return;
    try {
      await peopleApi.decline(offer.invitation.id);
      void queryClient.invalidateQueries({ queryKey: blendKeys.invitations });
      toast.success("Declined. Nobody is told.");
      onDeclined?.();
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t decline the invitation."));
      throw error;
    }
  };

  if (offer.member) {
    return (
      <div className="grid gap-4" data-testid="blend-join">
        <InvitationSummary offer={offer} />
        <Alert>
          <CheckCircle2 aria-hidden />
          <AlertTitle>You’re in this Blend already</AlertTitle>
          <AlertDescription>
            <Link href={blendHref(blendId)} className="font-medium underline underline-offset-4">
              Open the Blend
            </Link>
          </AlertDescription>
        </Alert>
      </div>
    );
  }

  const closed = offer.blend.status === "archived" || offer.blend.status === "expired";
  return (
    <form
      className="grid min-w-0 gap-6"
      data-testid="blend-join"
      onSubmit={(e) => {
        e.preventDefault();
        if (!offline) join.mutate();
      }}
    >
      <InvitationSummary offer={offer} />
      {offer.blend.full && !viewer && (
        <Alert>
          <AlertTriangle aria-hidden />
          <AlertTitle>There’s no place left in this Blend</AlertTitle>
          <AlertDescription>Joining may not work until someone leaves or the owner makes room.</AlertDescription>
        </Alert>
      )}
      {changed && (
        <Alert data-testid="blend-consent-changed">
          <AlertTriangle aria-hidden />
          <AlertTitle>The Blend changed what it asks for while you were deciding</AlertTitle>
          <AlertDescription>
            {changed.more.length > 0 && <p>It now also asks for: {changed.more.join(", ")}.</p>}
            {changed.less.length > 0 && <p>It no longer asks for: {changed.less.join(", ")}.</p>}
            {changed.more.length === 0 && changed.less.length === 0 && <p>Its request changed.</p>}
            <p>Your choices below are as you left them. Look at them again, then join.</p>
          </AlertDescription>
        </Alert>
      )}
      <div className="grid gap-2">
        <h2 className="text-lg font-semibold tracking-tight">Your choices</h2>
        <p className="max-w-2xl text-sm text-pretty text-muted-foreground">
          Nothing about you is read for this Blend until you join, and then only what you allow here. The switches start with what the Blend asks for and you allow by default in your Blend settings.
        </p>
      </div>
      <ConsentForm
        switches={offer.consent.switches}
        value={choices}
        onChange={setChoices}
        anonymity={offer.consent.anonymity}
        notes={offer.consent.notes}
        viewer={{ value: viewer, onChange: setViewer }}
        preview={{ data: preview.data, loading: preview.isFetching }}
      />
      {problem && (
        <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm" data-testid="blend-join-problem">
          {problem}
        </p>
      )}
      <OfflineNote what="Joining" />
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={join.isPending || offline || closed} data-testid="blend-join-submit">
          {join.isPending ? "Joining…" : viewer ? "Join as a viewer" : "Join"}
        </Button>
        {offer.invitation?.id && (
          <Button type="button" variant="outline" onClick={() => setDeclining(true)} disabled={offline}>
            Decline
          </Button>
        )}
        {cancel}
      </div>
      {closed && <p className="text-sm text-muted-foreground">This Blend is archived, so nobody can join it now.</p>}
      <ConfirmDialog
        open={declining}
        onOpenChange={setDeclining}
        title="Decline this invitation?"
        description="Whoever invited you isn’t told: for them it waits for an answer until it runs out. You won’t be told about invitations to this Blend for 30 days."
        confirmLabel="Decline"
        onConfirm={decline}
      />
    </form>
  );
}
