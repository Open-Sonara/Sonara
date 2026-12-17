"use client";

/**
 * Sonara Blend (Phase 42), W1: New Blend (`/blends/new`): type → people → rules → what you share → review. The draft
 * stays in the page, so going back, forward, or a step the server refuses loses nothing. Creating is joining: what you
 * share starts as it would when you join (what the Blend asks for and your own defaults allow) and every switch is sent.
 * The people you chose are invited once the Blend exists, and a link is made if you asked for one; then the Blend opens.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, X } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { BlendsOff } from "@/components/blend/blend-parts";
import { ConsentForm, usePreview } from "@/components/blend/people/consent-form";
import { CANT_INVITE, MadeLink, PeopleSearch } from "@/components/blend/people/invite-dialog";
import { OfflineNote, Section, Toggle, useOffline } from "@/components/blend/people/parts";
import { EssentialRules, MoreRules, SharingRequest, VotingRules } from "@/components/blend/settings/rules-editor";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { blendsApi, blendsOff, retryBlends } from "@/lib/blend/api";
import { CREATE_STEPS, type CreateDraft, type CreateStep, createBody, draftProblems, newDraft, peopleHint, stepOf, typeSummary, withType } from "@/lib/blend/create";
import { blendKeys } from "@/lib/blend/keys";
import { BLENDS_HOME, blendHref } from "@/lib/blend/nav";
import { hoursText, invitationDurations, type MadeInvitation, peopleApi } from "@/lib/blend/people";
import { draftErrors } from "@/lib/blend/rules";
import type { BlendDetail, BlendOptions, BlendRole } from "@/lib/blend/types";
import { labelOf, useBlendOptions } from "@/lib/blend/use-blends";
import { timeZones } from "@/lib/rewind/rewind";
import { cn } from "@/lib/utils";

const INVITE_ROLES: BlendRole[] = ["participant", "curator", "administrator", "viewer"];
const USES = [1, 2, 5, 10, 25, 50, 100];

type Errors = Record<string, string>;

function StepList({ step, onGo, reached }: { step: CreateStep; onGo: (s: CreateStep) => void; reached: number }) {
  const at = CREATE_STEPS.findIndex((s) => s.key === step);
  return (
    <nav aria-label="Steps">
      <ol className="flex flex-wrap gap-x-1 gap-y-2 text-sm">
        {CREATE_STEPS.map((s, i) => (
          <li key={s.key} className="flex items-center gap-1">
            {i > 0 && <span aria-hidden className="px-1 text-muted-foreground">/</span>}
            {i <= reached && i !== at ? (
              <button type="button" onClick={() => onGo(s.key)} className="min-h-6 rounded-sm px-1 text-muted-foreground underline-offset-4 outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                {i + 1}. {s.label}
              </button>
            ) : (
              <span aria-current={i === at ? "step" : undefined} className={cn("px-1", i === at ? "font-semibold" : "text-muted-foreground")}>
                {i + 1}. {s.label}
              </span>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}

function TypeStep({ draft, set, options, errors }: { draft: CreateDraft; set: (d: CreateDraft) => void; options: BlendOptions; errors: Errors }) {
  const [zones] = useState(timeZones);
  return (
    <div className="grid gap-5">
      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">Type</legend>
        <div className="grid gap-2 sm:grid-cols-2">
          {options.types.map((t) => {
            const facts = typeSummary(options, t.id);
            const checked = draft.type === t.id;
            return (
              <label key={t.id} className={cn("flex cursor-pointer items-start gap-2 rounded-xl border p-3 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring", checked && "border-foreground/50 bg-muted/40")} data-testid={`blend-type-${t.id}`}>
                <input type="radio" name="blend-type" checked={checked} onChange={() => set(withType(draft, options, t.id))} className="mt-1 size-4 accent-[var(--foreground)]" />
                <span className="grid gap-0.5">
                  <span className="text-sm font-medium">{t.label}</span>
                  <span className="text-xs text-muted-foreground">{t.description}</span>
                  {facts.length > 0 && <span className="text-xs text-muted-foreground">{facts.join(" · ")}</span>}
                </span>
              </label>
            );
          })}
        </div>
        <p className="text-xs text-muted-foreground">A type only starts the rules; you can change every rule in the next steps and later.</p>
      </fieldset>
      <FormField label="Name" error={errors.name}>
        {(c) => <Input {...c} value={draft.name} onChange={(e) => set({ ...draft, name: e.target.value })} maxLength={200} data-testid="blend-new-name" />}
      </FormField>
      <FormField label="Description" optional error={errors.description}>
        {(c) => <Textarea {...c} value={draft.description} onChange={(e) => set({ ...draft, description: e.target.value })} maxLength={2000} rows={2} />}
      </FormField>
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label={draft.type === "temporary" ? "Ends" : "Ends (optional)"} hint="In this browser’s time." error={errors.expires_at}>
          {(c) => <Input {...c} type="datetime-local" value={draft.ends} onChange={(e) => set({ ...draft, ends: e.target.value })} />}
        </FormField>
        <FormField label="Time zone" hint="Refreshes and “today” follow it." error={errors.timezone}>
          {(c) => (
            <>
              <Input {...c} list={zones.length > 0 ? `${c.id}-zones` : undefined} value={draft.timezone} onChange={(e) => set({ ...draft, timezone: e.target.value })} autoComplete="off" spellCheck={false} />
              {zones.length > 0 && (
                <datalist id={`${c.id}-zones`}>
                  {zones.map((z) => (
                    <option key={z} value={z} />
                  ))}
                </datalist>
              )}
            </>
          )}
        </FormField>
      </div>
    </div>
  );
}

function PeopleStep({ draft, set, options, errors }: { draft: CreateDraft; set: (d: CreateDraft) => void; options: BlendOptions; errors: Errors }) {
  const kind = options.types.find((t) => t.id === draft.type);
  const room = kind?.max_participants != null ? kind.max_participants - 1 : null;
  const full = room !== null && draft.people.length >= room;
  const hint = peopleHint(draft, options);
  const roleOptions = INVITE_ROLES.map((r) => ({ value: r, label: labelOf(options.roles, r) ?? r, description: options.roles.find((o) => o.id === r)?.description }));
  const maxHours = options.limits.invitation_max_days * 24;
  return (
    <div className="grid gap-5">
      <div className="grid gap-2">
        <p className="text-sm">People you choose are invited when the Blend is made. Each of them decides what they share before they join; nothing about them is used before.</p>
        {draft.people.length > 0 && (
          <ul className="grid gap-2" aria-label="People to invite">
            {draft.people.map((choice, i) => (
              <li key={choice.person.id} className="flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2" data-testid="blend-new-person">
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium">{choice.person.name}</span>
                  <span className="block truncate text-xs text-muted-foreground">@{choice.person.username}</span>
                </span>
                <SelectField
                  aria-label={`Role of ${choice.person.name}`}
                  className="w-44"
                  value={choice.role}
                  onValueChange={(role) => set({ ...draft, people: draft.people.map((c, j) => (j === i ? { ...c, role } : c)) })}
                  options={roleOptions}
                />
                <Button type="button" variant="ghost" size="icon-sm" onClick={() => set({ ...draft, people: draft.people.filter((_, j) => j !== i) })} aria-label={`Don’t invite ${choice.person.name}`}>
                  <X aria-hidden />
                </Button>
              </li>
            ))}
          </ul>
        )}
        {errors.people && (
          <p className="text-[0.8rem] text-destructive" role="alert">
            {errors.people}
          </p>
        )}
        {full ? (
          <p className="text-sm text-muted-foreground">A {kind?.label} Blend has room for {kind?.max_participants} people, you included.</p>
        ) : (
          <PeopleSearch exclude={draft.people.map((c) => c.person.id)} actionLabel={(p) => `Add ${p.name}`} actionText="Add" onPick={(person) => set({ ...draft, people: [...draft.people, { person, role: "participant" }] })} />
        )}
        {draft.people.length > 0 && (
          <FormField label="Message with the invitations" optional>
            {(c) => <Textarea {...c} value={draft.message} onChange={(e) => set({ ...draft, message: e.target.value })} maxLength={500} rows={2} />}
          </FormField>
        )}
      </div>
      {options.limits.allow_links && (
        <div className="grid gap-3 border-t pt-4">
          <Toggle title="Also make a link" description="For people with an account here who aren’t in the list, such as a group chat. Its address is shown once." checked={draft.link.make} onChange={(make) => set({ ...draft, link: { ...draft.link, make } })} testId="blend-new-link" />
          {draft.link.make && (
            <div className="grid gap-3 sm:grid-cols-3">
              <FormField label="Joins as">{(c) => <SelectField {...c} value={draft.link.role} onValueChange={(role) => set({ ...draft, link: { ...draft.link, role } })} options={roleOptions} />}</FormField>
              <FormField label="Works for">
                {(c) => <SelectField {...c} value={String(draft.link.hours)} onValueChange={(v) => set({ ...draft, link: { ...draft.link, hours: Number(v) } })} options={invitationDurations(maxHours, Math.min(168, maxHours)).map((h) => ({ value: String(h), label: hoursText(h) }))} />}
              </FormField>
              <FormField label="Can be used">
                {(c) => (
                  <SelectField
                    {...c}
                    value={draft.link.max_uses === null ? "any" : String(draft.link.max_uses)}
                    onValueChange={(v) => set({ ...draft, link: { ...draft.link, max_uses: v === "any" ? null : Number(v) } })}
                    options={[...USES.map((n) => ({ value: String(n), label: n === 1 ? "Once" : `${n} times` })), { value: "any", label: "As long as there’s room" }]}
                  />
                )}
              </FormField>
            </div>
          )}
        </div>
      )}
      {options.limits.guests_enabled && (
        <div className="border-t pt-4">
          <Toggle title="Allow guests" description="People without an account, through guest links you make later in Participants." checked={draft.allow_guests} onChange={(allow_guests) => set({ ...draft, allow_guests })} />
        </div>
      )}
      {hint && <p className="text-sm text-muted-foreground">{hint}</p>}
    </div>
  );
}

function RulesStep({ draft, set, options, errors }: { draft: CreateDraft; set: (d: CreateDraft) => void; options: BlendOptions; errors: Errors }) {
  const onChange = (settings: CreateDraft["settings"]) => set({ ...draft, settings });
  return (
    <div className="grid gap-5">
      <EssentialRules settings={draft.settings} onChange={onChange} options={options} errors={errors} />
      <MoreRules settings={draft.settings} onChange={onChange} options={options} errors={errors} type={draft.type} />
      <Section title="Voting">
        <VotingRules settings={draft.settings} onChange={onChange} options={options} errors={errors} />
      </Section>
      <Section title="What it asks of people" description="Each person decides for themselves when they join; asking doesn’t turn anything on.">
        <SharingRequest settings={draft.settings} onChange={onChange} options={options} />
      </Section>
    </div>
  );
}

function ShareStep({ draft, set, options }: { draft: CreateDraft; set: (d: CreateDraft) => void; options: BlendOptions }) {
  const switches = options.switches.map((s) => ({ id: s.id, label: s.label, description: s.description, requested: draft.settings.sharing_request[s.id] === true }));
  const preview = usePreview(draft.choices, null, null);
  return (
    <div className="grid gap-3">
      <p className="text-sm">Starting a Blend is joining it. What’s on below is what the Blend asks for and your own defaults allow; nothing else.</p>
      <ConsentForm switches={switches} value={draft.choices} onChange={(choices) => set({ ...draft, choices })} anonymity={null} preview={{ data: preview.data, loading: preview.isFetching }} />
      <p className="text-xs text-muted-foreground">You start the Blend under your name. Once at least three people’s taste counts, you can take part without it in My privacy.</p>
    </div>
  );
}

function ReviewStep({ draft, options }: { draft: CreateDraft; options: BlendOptions }) {
  const kind = options.types.find((t) => t.id === draft.type);
  const r = draft.settings.rules;
  const on = options.switches.filter((s) => draft.choices.sharing[s.id] === true).map((s) => s.label);
  const rows: [string, string][] = [
    ["Name", draft.name.trim() || "—"],
    ["Type", kind?.label ?? draft.type],
    ["Ends", draft.ends ? new Date(draft.ends).toLocaleString() : "Doesn’t end"],
    ["Length", `${r.length.value} ${r.length.unit}`],
    ["Familiar music", `About ${r.familiarity}%`],
    ["A new playlist", labelOf(options.cadences, draft.settings.refresh.cadence) ?? draft.settings.refresh.cadence],
    ["Clean music only", r.content.explicit === "clean_only" ? "Yes" : "No"],
    ["Mode", labelOf(options.modes, draft.settings.mode) ?? draft.settings.mode],
    ["Votes", draft.settings.voting.enabled ? (labelOf(options.veto_rules, draft.settings.voting.rule) ?? draft.settings.voting.rule) : "No voting"],
    ["Invited", draft.people.length > 0 ? draft.people.map((c) => `${c.person.name} (${(labelOf(options.roles, c.role) ?? c.role).toLowerCase()})`).join(", ") : "Nobody yet"],
    ["Link", draft.link.make ? `${labelOf(options.roles, draft.link.role) ?? draft.link.role}, works for ${hoursText(draft.link.hours)}` : "None"],
    ["You share", on.length > 0 ? on.join(", ") : "Nothing"],
  ];
  return (
    <dl className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[max-content_minmax(0,1fr)]" data-testid="blend-new-review">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-muted-foreground">{k}</dt>
          <dd className="min-w-0 break-words">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

interface Outcome {
  blend: BlendDetail;
  invited: { name: string; ok: boolean }[];
  link: MadeInvitation | null;
  linkFailed: string | null;
}

function Done({ outcome }: { outcome: Outcome }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  const { blend } = outcome;
  return (
    <div className="grid gap-4" data-testid="blend-created">
      <h2 ref={heading} tabIndex={-1} className="text-lg font-semibold tracking-tight outline-none">
        “{blend.name}” is ready
      </h2>
      <p className="text-sm">{blend.has_playlist ? "Its first playlist is there." : "The playlist is made when the first person joins."}</p>
      {outcome.invited.length > 0 && (
        <ul className="grid gap-1 text-sm" aria-label="Invitations">
          {outcome.invited.map((r) => (
            <li key={r.name} className="flex items-start gap-2">
              {r.ok ? <Check className="mt-0.5 size-4 shrink-0" aria-hidden /> : <X className="mt-0.5 size-4 shrink-0" aria-hidden />}
              {r.ok ? `${r.name} is invited and will be told.` : `${r.name}: ${CANT_INVITE}`}
            </li>
          ))}
        </ul>
      )}
      {outcome.link && <MadeLink made={outcome.link} />}
      {outcome.linkFailed && <p className="text-sm text-destructive">The link wasn’t made: {outcome.linkFailed} You can make one in Participants.</p>}
      <div className="flex flex-wrap gap-2">
        <Button asChild>
          <Link href={blendHref(blend.id)}>Open the Blend</Link>
        </Button>
        <Button asChild variant="outline">
          <Link href={blendHref(blend.id, "/participants?invite=1")}>Invite more people</Link>
        </Button>
      </div>
    </div>
  );
}

function Wizard({ options }: { options: BlendOptions }) {
  const params = useSearchParams();
  const router = useRouter();
  const queryClient = useQueryClient();
  const offline = useOffline();
  const prefs = useQuery({ queryKey: blendKeys.preferences, queryFn: blendsApi.preferences, retry: retryBlends });
  const [draft, setDraft] = useState<CreateDraft | null>(null);
  const [step, setStep] = useState<CreateStep>("type");
  const [reached, setReached] = useState(0);
  const [tried, setTried] = useState<Set<CreateStep>>(new Set());
  const [serverErrors, setServerErrors] = useState<Errors>({});
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const moved = useRef(false);

  if (draft === null && !prefs.isPending) {
    const type = params.get("type");
    setDraft(newDraft(options, prefs.data ?? null, type && options.types.some((t) => t.id === type) ? type : undefined));
  }
  useEffect(() => {
    if (moved.current) heading.current?.focus();
    moved.current = true;
  }, [step]);

  const create = useMutation({
    mutationFn: async (d: CreateDraft): Promise<Outcome> => {
      const blend = await blendsApi.create(createBody(d, options));
      const invited: Outcome["invited"] = [];
      for (const choice of d.people) {
        try {
          await peopleApi.invite(blend.id, { user_id: choice.person.id, role: choice.role, message: d.message.trim() || undefined });
          invited.push({ name: choice.person.name, ok: true });
        } catch {
          invited.push({ name: choice.person.name, ok: false });
        }
      }
      let link: MadeInvitation | null = null;
      let linkFailed: string | null = null;
      if (d.link.make) {
        try {
          link = await peopleApi.invite(blend.id, { role: d.link.role, expires_in_hours: d.link.hours, max_uses: d.link.max_uses, message: d.message.trim() || undefined });
        } catch (error) {
          linkFailed = errorMessage(error, "Something went wrong.");
        }
      }
      return { blend, invited, link, linkFailed };
    },
    onSuccess: (result) => {
      queryClient.setQueryData(blendKeys.detail(result.blend.id), result.blend);
      void queryClient.invalidateQueries({ queryKey: blendKeys.list });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      if (result.invited.length === 0 && !result.link && !result.linkFailed) {
        toast.success(`“${result.blend.name}” is ready.`);
        router.push(blendHref(result.blend.id));
        return;
      }
      setOutcome(result);
    },
    onError: (error) => {
      if (isApiError(error) && error.status === 422) {
        const fields = draftErrors(error.fieldErrors);
        setServerErrors(fields);
        const first = Object.keys(fields)[0];
        if (first) {
          const s = stepOf(first.replace(/^settings\./, ""));
          setTried((t) => new Set(t).add(s));
          setStep(s);
        }
        toast.error("Something needs another look.");
        return;
      }
      toast.error(errorMessage(error, "Couldn’t start the Blend."));
    },
  });

  if (outcome) return <Done outcome={outcome} />;
  if (!draft)
    return (
      <LoadingRegion label="Loading">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );

  const problems = draftProblems(draft, options);
  const errorsOf = (s: CreateStep): Errors => {
    const own = Object.fromEntries(Object.entries(serverErrors).filter(([k]) => stepOf(k.replace(/^settings\./, "")) === s));
    return { ...(tried.has(s) ? (problems[s] ?? {}) : {}), ...own };
  };
  const at = CREATE_STEPS.findIndex((s) => s.key === step);
  const set = (d: CreateDraft) => {
    setDraft(d);
    setServerErrors({});
  };
  const go = (s: CreateStep) => setStep(s);
  const next = () => {
    setTried((t) => new Set(t).add(step));
    if (problems[step] && Object.keys(problems[step] ?? {}).length > 0) return;
    const n = CREATE_STEPS[at + 1];
    if (n) {
      setStep(n.key);
      setReached((r) => Math.max(r, at + 1));
    }
  };
  const submit = () => {
    const all = CREATE_STEPS.map((s) => s.key);
    setTried(new Set(all));
    const firstBad = all.find((s) => Object.keys(problems[s] ?? {}).length > 0);
    if (firstBad) {
      setStep(firstBad);
      toast.error("Something needs another look.");
      return;
    }
    create.mutate(draft);
  };
  const title = CREATE_STEPS[at]?.label ?? "";

  return (
    <form
      className="grid gap-5"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        if (step === "review") submit();
        else next();
      }}
      data-testid="blend-new"
    >
      <StepList step={step} onGo={go} reached={reached} />
      <OfflineNote what="The Blend" />
      <section aria-labelledby="blend-new-step" className="grid gap-4 rounded-2xl border border-border/70 bg-muted/20 p-4 sm:p-5">
        <h3 id="blend-new-step" ref={heading} tabIndex={-1} className="text-base font-semibold tracking-tight outline-none">
          {title}
        </h3>
        {step === "type" && <TypeStep draft={draft} set={set} options={options} errors={errorsOf("type")} />}
        {step === "people" && <PeopleStep draft={draft} set={set} options={options} errors={errorsOf("people")} />}
        {step === "rules" && <RulesStep draft={draft} set={set} options={options} errors={errorsOf("rules")} />}
        {step === "share" && <ShareStep draft={draft} set={set} options={options} />}
        {step === "review" && <ReviewStep draft={draft} options={options} />}
        {Object.keys(errorsOf(step)).length > 0 && (
          <p className="text-sm text-destructive" role="alert">
            Some fields on this step need another look.
          </p>
        )}
      </section>
      <div className="flex flex-wrap items-center gap-2">
        {at > 0 && (
          <Button type="button" variant="outline" onClick={() => setStep(CREATE_STEPS[at - 1]?.key ?? "type")} disabled={create.isPending}>
            Back
          </Button>
        )}
        {step === "review" ? (
          <Button type="submit" disabled={create.isPending || offline} data-testid="blend-new-create">
            {create.isPending ? "Starting…" : "Start the Blend"}
          </Button>
        ) : (
          <Button type="submit" data-testid="blend-new-next">
            Next
          </Button>
        )}
        <Button asChild variant="ghost">
          <Link href={BLENDS_HOME}>Cancel</Link>
        </Button>
      </div>
    </form>
  );
}

export function CreatePage() {
  const options = useBlendOptions();
  if (options.isPending)
    return (
      <LoadingRegion label="Loading">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (blendsOff(options.error)) return <BlendsOff />;
  if (options.isError) return <ErrorState error={options.error} title="Couldn’t load the choices for a Blend" onRetry={() => void options.refetch()} />;
  if (!options.data.can_create)
    return (
      <EmptyState
        title="You can’t start Blends"
        description="Starting a Blend needs the blend.use permission; ask an administrator. You can still join Blends you’re invited to."
        action={
          <Button asChild variant="outline">
            <Link href="/blends/invitations">Your invitations</Link>
          </Button>
        }
      />
    );
  return (
    <div className="grid min-w-0 gap-4">
      <h2 className="text-xl font-semibold tracking-tight">New Blend</h2>
      <Wizard options={options.data} />
    </div>
  );
}
