"use client";

/**
 * Sonara Insights (Phase 43, 58.41), W5: the public profile: who may see it, which statistics are on it and of what time, and
 * the page as others see it, before it is on. Nothing changes for others until it's saved.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { publicUrls } from "@/lib/developer/developer";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { linksApi, profileApi } from "@/lib/insights/w5/api";
import { busyDelay, retryBusy } from "@/lib/insights/w5/busy";
import { sharingKeys } from "@/lib/insights/w5/keys";
import { draftOf, hasLimit, hasPeriod, isOn, type ProfileDraft, sameProfile, statisticOf, statisticText, withStatistic } from "@/lib/insights/w5/profile";
import type { InsightsProfile, ProfileConfig, ProfileStatistic, Visibility } from "@/lib/insights/w5/types";
import { delayOptions, VISIBILITIES } from "@/lib/insights/w5/words";
import { cn } from "@/lib/utils";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { Note } from "../parts";
import { NewAddress } from "../share-dialog";
import { Choice } from "../sharing/choice";
import { DelayField, OutsidePeriodField, type Until, untilInstant, UntilField } from "../sharing/fields";
import { useFocusReturn } from "@/components/ui/use-focus-return";
import { ProfileStatistics } from "../sharing/link-page";
import { InNoNumber, Problems } from "../sharing/notes";

const PAUSE = 600;
const LINK = "rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";
const AS_PAGE = "page";

/** A statistic that is on: what it shows in a line, and fields for a time and a delay of its own behind a button. */
function StatisticFields({ name, label, value, config, onChange }: { name: string; label: string; value: ProfileStatistic; config: ProfileConfig; onChange: (changes: Partial<ProfileStatistic>) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="grid gap-4 pb-4">
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 rounded-lg bg-muted/50 px-3 py-2">
        <p className="min-w-0 flex-1 basis-40 text-sm text-pretty first-letter:uppercase">{statisticText(config, name)}</p>
        <Button type="button" variant="outline" size="sm" aria-expanded={open} aria-label={open ? `Done with ${label}` : `Change ${label}`} onClick={() => setOpen((o) => !o)}>
          {open ? "Done" : "Change"}
        </Button>
      </div>
      {open && (
        <div className="grid gap-4 sm:grid-cols-2" role="group" aria-label={label}>
          {hasPeriod(name) && <OutsidePeriodField value={value.period ?? null} onChange={(period) => onChange({ period: period ?? undefined })} inherit="As the whole page" />}
          <FormField label="Leave out">
            {(c) => <SelectField {...c} value={typeof value.delay_days === "number" ? String(value.delay_days) : AS_PAGE} onValueChange={(v) => onChange({ delay_days: v === AS_PAGE ? undefined : Number(v) })} options={[{ value: AS_PAGE, label: "As the whole page" }, ...delayOptions(value.delay_days ?? config.delay_days)]} />}
          </FormField>
          {hasLimit(name) && <FormField label="How many">{(c) => <SelectField {...c} value={String(value.limit)} onValueChange={(v) => onChange({ limit: Number(v) })} options={[...new Set([1, 3, 5, 10, value.limit])].sort((a, b) => a - b).map((n) => ({ value: String(n), label: String(n) }))} />}</FormField>}
        </div>
      )}
    </div>
  );
}

/** The page as visitors get it, for what is chosen now, with the reasons for what is missing (they don't see those). */
function Preview({ config }: { config: ProfileConfig }) {
  const settled = useDebouncedValue(config, PAUSE);
  const on = isOn(settled);
  const preview = useQuery({ queryKey: sharingKeys.profilePreview(settled), queryFn: () => profileApi.preview(settled), enabled: on, retry: retryBusy, retryDelay: busyDelay, placeholderData: keepPreviousData, staleTime: 30_000 });
  return (
    <section className="grid min-w-0 content-start gap-3" aria-labelledby="profile-preview">
      <div className="grid gap-0.5">
        <h3 id="profile-preview" className="text-base font-semibold">
          As others see it
        </h3>
        <p className="text-sm text-pretty text-muted-foreground">With what you chose, also before you save it.</p>
      </div>
      {!on ? (
        <p className="rounded-xl border border-dashed px-4 py-10 text-center text-sm text-muted-foreground">Nothing is on the page. Turn a statistic on to see it here.</p>
      ) : preview.isPending ? (
        <div role="status" aria-label="Making the preview" className="grid gap-3">
          <Skeleton className="h-40 rounded-2xl" aria-hidden />
          <Skeleton className="h-40 rounded-2xl" aria-hidden />
        </div>
      ) : preview.isError ? (
        <ErrorState error={preview.error} title="Couldn’t make the preview" onRetry={() => void preview.refetch()} />
      ) : (
        <div className="grid min-w-0 gap-4" data-testid="profile-preview" aria-busy={preview.isFetching || undefined}>
          <div className={cn("grid min-w-0 gap-4 rounded-2xl border bg-muted/30 p-3 transition-opacity motion-reduce:transition-none sm:p-4", preview.isFetching && "opacity-60")}>
            <p className="font-semibold break-words" dir="auto">
              {preview.data.name ? `Listening statistics, from ${preview.data.name}` : "Listening statistics"}
            </p>
            <ProfileStatistics statistics={preview.data.statistics} level={3} />
          </div>
          {preview.data.statistics.some((s) => !s.content && s.achievements.length === 0) && <p className="text-sm text-pretty text-muted-foreground">Why a statistic is missing is only written here. Others read that there isn’t enough to show yet.</p>}
          <InNoNumber hidden={preview.data.left_out} />
        </div>
      )}
    </section>
  );
}

/** A link to the profile. What it opens is the profile as it is at that time. */
function LinkDialog({ onClose }: { onClose: () => void }) {
  const focus = useFocusReturn();
  const queryClient = useQueryClient();
  const links = useQuery({ queryKey: sharingKeys.links, queryFn: () => linksApi.list() });
  const [label, setLabel] = useState("");
  const [until, setUntil] = useState<Until>({ choice: "30", day: "" });
  const ends = untilInstant(until, links.data?.max_days);
  const make = useMutation({
    gcTime: 0, // its address isn't kept in the page's memory afterwards
    mutationFn: () => linksApi.create({ kind: "profile", mode: "live", delay_days: 0, label: label.trim(), expires_at: ends }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: sharingKeys.links }),
    onError: () => {},
  });
  return (
    <Dialog open onOpenChange={(open) => !open && !make.isPending && onClose()}>
      <DialogContent className="sm:max-w-lg" data-testid="profile-link-dialog" {...focus}>
        <DialogHeader>
          <DialogTitle>{make.data ? "A link to your profile" : "Make a link to your profile"}</DialogTitle>
          <DialogDescription>It opens your profile as it is then: what you change here changes there. While your profile is private, it opens nothing.</DialogDescription>
        </DialogHeader>
        {make.data ? (
          <NewAddress link={make.data.link} url={make.data.url} onDone={onClose} />
        ) : (
          <form
            noValidate
            className="grid gap-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (ends) make.mutate();
            }}
          >
            <UntilField value={until} onChange={setUntil} maxDays={links.data?.max_days} />
            <FormField label="Name for your list" optional hint="Only you see it.">
              {(c) => <Input {...c} value={label} maxLength={120} onChange={(e) => setLabel(e.target.value)} autoComplete="off" />}
            </FormField>
            {make.isError && <ErrorState error={make.error} title="Couldn’t make the link" />}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={onClose} disabled={make.isPending}>
                Cancel
              </Button>
              <Button type="submit" disabled={make.isPending || links.isPending || !ends} data-testid="profile-link-submit">
                {make.isPending ? "Making the link…" : "Make the link"}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** Where the page is now, as saved. */
function Where({ profile, canMake }: { profile: InsightsProfile; canMake: boolean }) {
  const [linking, setLinking] = useState(false);
  if (profile.visibility === "private") return null;
  const nothingOn = !isOn(profile.config);
  const address = profile.handle ? publicUrls(typeof window === "undefined" ? "" : window.location.origin, profile.handle).find((u) => u.url.endsWith("/statistics"))?.url : undefined;
  return (
    <section className="grid justify-items-start gap-3 rounded-2xl border bg-card p-5" aria-labelledby="profile-where" data-testid="profile-where">
      <h3 id="profile-where" className="text-base font-semibold">
        Where others find it
      </h3>
      {nothingOn && <p className="text-sm text-pretty text-muted-foreground">Nothing on it is turned on, so nobody sees anything yet.</p>}
      <p className="text-sm text-pretty text-muted-foreground">
        With a link, as a page that works without an account. Your links are in{" "}
        <Link href="/insights/shared?view=sharing" className={LINK}>
          What you share
        </Link>
        .
      </p>
      {canMake && !nothingOn && (
        <Button variant="outline" onClick={() => setLinking(true)} disabled={!profile.available} data-testid="profile-link">
          <Link2 aria-hidden /> Make a link
        </Button>
      )}
      {profile.visibility === "public" &&
        (address ? (
          <div className="grid w-full min-w-0 gap-1">
            <p className="text-sm text-pretty text-muted-foreground">At your public address, as data for websites and apps:</p>
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <code className="min-w-0 flex-1 basis-56 rounded-md border bg-background/40 px-2 py-1 font-mono text-xs break-all">{address}</code>
              <CopyButton value={address} label="Copy" />
            </div>
          </div>
        ) : (
          <p className="text-sm text-pretty text-muted-foreground" data-testid="profile-no-handle">
            You have no public handle, so there is no public address yet.{" "}
            <Link href="/settings/privacy#public-profile" className={LINK}>
              Choose a handle
            </Link>
          </p>
        ))}
      {linking && <LinkDialog onClose={() => setLinking(false)} />}
    </section>
  );
}

function Editor({ profile }: { profile: InsightsProfile }) {
  const queryClient = useQueryClient();
  const allowed = useInsightsStatus().data?.can_create; // undefined: not known yet
  const canMake = allowed === true;
  const saved = draftOf(profile);
  const [draft, setDraft] = useState<ProfileDraft>(saved);
  const set = (changes: Partial<ProfileConfig>) => setDraft((d) => ({ ...d, config: { ...d.config, ...changes } }));
  const dirty = !sameProfile(draft, saved);
  const save = useMutation({
    mutationFn: () => profileApi.save(draft.visibility, draft.config),
    onSuccess: (next) => {
      queryClient.setQueryData(sharingKeys.profile, next);
      void queryClient.invalidateQueries({ queryKey: sharingKeys.links }); // a private profile closes its links
      setDraft(draftOf(next));
      toast.success(next.visibility === "private" ? "Saved. Only you see it." : "Saved. Others see it like this now.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save your profile.")),
  });
  const { config } = draft;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-8 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div className="grid min-w-0 content-start gap-6">
        {!profile.available && profile.reason && <Problems problems={[profile.reason]} />}
        {allowed === false && <Note testId="profile-no-permission">You need the insights.use permission to change this page. An administrator can give it to your role.</Note>}
        <form
          noValidate
          className="grid min-w-0 gap-6"
          data-testid="profile-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (dirty) save.mutate();
          }}
        >
          <fieldset disabled={!canMake || save.isPending} className="m-0 grid min-w-0 gap-6 border-0 p-0">
            <Choice
              label="Who can see it"
              value={draft.visibility}
              onChange={(visibility) => setDraft((d) => ({ ...d, visibility }))}
              options={(Object.keys(VISIBILITIES) as Visibility[]).map((v) => ({ value: v, ...VISIBILITIES[v], disabled: v !== "private" && !profile.available && draft.visibility !== v }))}
            />
            <section className="grid gap-4" aria-labelledby="profile-all">
              <h3 id="profile-all" className="text-base font-semibold">
                The whole page
              </h3>
              <div className="grid gap-4 sm:grid-cols-2">
                <OutsidePeriodField value={config.period} onChange={(period) => period && set({ period })} />
                <DelayField value={config.delay_days} onChange={(delay_days) => set({ delay_days })} hint="So nobody can follow what you’re playing now." />
              </div>
              <div className="divide-y border-y">
                <SwitchRow title="Show my name" description="Your display name, never the name you sign in with." control={(c) => <Switch {...c} checked={config.show_name} onCheckedChange={(show_name) => set({ show_name })} />} />
                <SwitchRow title="Count imported history" description="Also what you listened to elsewhere and imported." control={(c) => <Switch {...c} checked={config.include_imported} onCheckedChange={(include_imported) => set({ include_imported })} />} />
              </div>
            </section>
            <section className="grid gap-2" aria-labelledby="profile-statistics">
              <div className="grid gap-0.5">
                <h3 id="profile-statistics" className="text-base font-semibold">
                  What is on it
                </h3>
                <p className="text-sm text-pretty text-muted-foreground">Each statistic is off until you turn it on.</p>
              </div>
              <ul className="divide-y border-y">
                {profile.statistics.map((s) => {
                  const one = statisticOf(config, s.key);
                  return (
                    <li key={s.key} data-testid={`profile-statistic-${s.key}`}>
                      <SwitchRow title={s.label} description={s.description} control={(c) => <Switch {...c} checked={one.on} onCheckedChange={(on) => setDraft((d) => ({ ...d, config: withStatistic(d.config, s.key, { on }) }))} />} />
                      {one.on && <StatisticFields name={s.key} label={s.label} value={one} config={config} onChange={(changes) => setDraft((d) => ({ ...d, config: withStatistic(d.config, s.key, changes) }))} />}
                    </li>
                  );
                })}
              </ul>
            </section>
          </fieldset>
          {canMake && (
            <div className="flex flex-wrap items-center gap-2">
              <Button type="submit" disabled={!dirty || save.isPending} data-testid="profile-save">
                {save.isPending ? "Saving…" : "Save"}
              </Button>
              {dirty && (
                <Button type="button" variant="ghost" onClick={() => setDraft(saved)} disabled={save.isPending}>
                  Undo changes
                </Button>
              )}
              <p className="text-sm text-muted-foreground" aria-live="polite">
                {dirty ? "Not saved yet: others don’t see this." : ""}
              </p>
            </div>
          )}
        </form>
        <Where profile={profile} canMake={canMake} />
      </div>
      <Preview config={config} />
    </div>
  );
}

export function ProfilePage() {
  const profile = useQuery({ queryKey: sharingKeys.profile, queryFn: profileApi.get });
  if (profile.isPending)
    return (
      <LoadingRegion label="Loading your public profile">
        <ListSkeleton rows={5} />
      </LoadingRegion>
    );
  if (profile.isError) return <ErrorState error={profile.error} title="Couldn’t load your public profile" onRetry={() => void profile.refetch()} />;
  return <Editor profile={profile.data} />;
}
