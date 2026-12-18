"use client";

/**
 * Sonara Insights (Phase 43, 58.41), W5: one dialog for sharing a report, a dashboard or a card, with people of this server or
 * with a link that works without an account. What is shown as the preview is the server's: exactly what they get. It is sent
 * along (`digest`) when sharing, and the server refuses when it would be something else by then: the new one is shown first.
 *
 *     <ShareButton target={{ kind: "dashboard", dashboardId, name }} />
 *     <ShareDialog target={{ kind: "report", runId: run.id, reportId: report.id, name }} open={open} onOpenChange={setOpen} />
 *
 * Show it behind `insightsPageBuilt("shared")`. `ShareButton` is nothing for people who may not make shares.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link2, Share2, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useId, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { linksApi, sharesApi } from "@/lib/insights/w5/api";
import { busyDelay, retryBusy } from "@/lib/insights/w5/busy";
import { sharingKeys } from "@/lib/insights/w5/keys";
import type { CardAsk, DesignChoice, InsightsLink, LinkAsk, LinkMode, ShareAsk, SharePreview } from "@/lib/insights/w5/types";
import { linkName } from "@/lib/insights/w5/words";
import { formatDate } from "@/lib/utils/format";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { cn } from "@/lib/utils";
import { CardPictureView, useObjectUrl } from "./sharing/card-picture";
import { DelayField, FOREVER, type Until, untilInstant, UntilField } from "./sharing/fields";
import { LinkPageBody, linkPageAbout, linkPageTitle } from "./sharing/link-page";
import { InNoNumber, NotPart, Problems } from "./sharing/notes";
import { SharedPageView } from "./sharing/page-view";
import { asInput, hasRecipients, NOBODY, RecipientPicker } from "./sharing/recipients";
import { useCardPicture, useLinkPicture } from "./sharing/use-pictures";

export type ShareTarget =
  /** `runId`: the report as it was made; null while it never was (then only its setup can be shared). */
  | { kind: "report"; name: string; runId: string | null; reportId?: string | null }
  | { kind: "dashboard"; name: string; dashboardId: string }
  | { kind: "card"; name: string; card: CardAsk; design: DesignChoice };

/** What goes out: the numbers as they are now, or only the way it is set up. */
type What = "numbers" | "setup";

const NOUN = { report: "report", dashboard: "dashboard", card: "card" } as const;
const PAUSE = 500;

function canShareSetup(target: ShareTarget): boolean {
  return target.kind === "dashboard" || (target.kind === "report" && Boolean(target.reportId));
}

function shareAsk(target: ShareTarget, what: What, title: string): ShareAsk {
  const named = title ? { title } : {};
  if (target.kind === "card") return { kind: "card", card: { ...target.card, hide: true }, design: target.design, ...named };
  if (what === "setup") return target.kind === "dashboard" ? { kind: "setup", dashboard_id: target.dashboardId, ...named } : { kind: "setup", report_id: target.reportId ?? undefined, ...named };
  return target.kind === "dashboard" ? { kind: "dashboard", dashboard_id: target.dashboardId, ...named } : { kind: "report", run_id: target.runId ?? undefined, ...named };
}

function linkAsk(target: ShareTarget, options: LinkOptions): LinkAsk {
  const common = { delay_days: options.delay, include_imported: options.imported, show_name: options.name };
  if (target.kind === "card") return { kind: "card", mode: options.mode, card: { ...target.card, hide: true, include_imported: undefined }, design: target.design, ...common };
  return { kind: "report", mode: "snapshot", ...(target.kind === "dashboard" ? { dashboard_id: target.dashboardId } : { run_id: target.runId ?? undefined }), ...common };
}

/** 409 `changed`: the numbers moved on between the preview and the button. */
const hasChanged = (error: unknown): boolean => isApiError(error) && error.status === 409 && error.details?.reason === "changed";

function Choice<T extends string>({ label, value, onChange, options }: { label: string; value: T; onChange: (value: T) => void; options: { value: T; label: string; detail: string; disabled?: boolean }[] }) {
  const id = useId();
  return (
    <div className="grid content-start gap-2">
      <p id={`${id}-label`} className="text-sm font-medium">
        {label}
      </p>
      <RadioGroup value={value} onValueChange={(v) => onChange(v as T)} aria-labelledby={`${id}-label`} className="grid gap-2">
        {options.map((o) => (
          <div key={o.value} className={cn("flex items-start gap-2", o.disabled && "opacity-60")}>
            <RadioGroupItem value={o.value} id={`${id}-${o.value}`} className="mt-0.5" disabled={o.disabled} aria-describedby={`${id}-${o.value}-detail`} />
            <div className="grid gap-0.5">
              <Label htmlFor={`${id}-${o.value}`} className="font-normal">
                {o.label}
              </Label>
              <p id={`${id}-${o.value}-detail`} className="text-[0.8rem] text-pretty text-muted-foreground">
                {o.detail}
              </p>
            </div>
          </div>
        ))}
      </RadioGroup>
    </div>
  );
}

/** The frame around a preview: the same states for both tabs. */
function Preview({ title, query, children }: { title: string; query: { isPending: boolean; isFetching: boolean; isError: boolean; error: unknown; failureCount: number; refetch: () => unknown }; children: ReactNode }) {
  const id = useId();
  return (
    <section className="grid min-w-0 gap-2" aria-labelledby={id}>
      <h3 id={id} className="text-sm font-semibold">
        {title}
      </h3>
      <div className="min-w-0 rounded-2xl border bg-muted/30 p-3 sm:p-4" aria-busy={query.isFetching || undefined} data-testid="share-preview">
        {query.isPending ? (
          <div role="status" className="grid gap-3">
            <span className="text-sm text-muted-foreground">{query.failureCount > 0 ? "Still counting it the way others see it…" : "Counting it the way others see it…"}</span>
            <Skeleton className="h-48 rounded-xl" aria-hidden />
          </div>
        ) : query.isError ? (
          <ErrorState error={query.error} title="Couldn’t make the preview" onRetry={() => void query.refetch()} />
        ) : (
          <div className={cn("grid min-w-0 gap-4 transition-opacity motion-reduce:transition-none", query.isFetching && "opacity-60")}>{children}</div>
        )}
      </div>
    </section>
  );
}

function ChangedNote() {
  return (
    <p role="alert" className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm" data-testid="share-changed">
      <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
      <span className="text-pretty">The numbers changed since you looked at the preview, so nothing was shared. Look at it again, then share it.</span>
    </p>
  );
}

// --- with people ----------------------------------------------------------------------------------------------------------------------

/** What people of this server get, as the preview has it. */
export function ShareContentView({ preview, target }: { preview: Pick<SharePreview, "content">; target: ShareTarget }) {
  const { page, setup, card } = preview.content;
  const picture = useCardPicture(target.kind === "card" ? { card: { ...target.card, hide: true }, design: target.design } : null, Boolean(card?.content));
  const src = useObjectUrl(picture.data?.blob);
  if (card?.content) return <CardPictureView src={src} content={card.content} pictures={card.pictures} design={card.design} problem={picture.isError ? errorMessage(picture.error, "Couldn’t draw it.") : undefined} />;
  if (page) return <SharedPageView page={page} level={3} />;
  if (setup)
    return (
      <div className="grid gap-1 text-sm">
        <p className="font-medium" dir="auto">
          {setup.name}
        </p>
        <p className="text-pretty text-muted-foreground">
          The way this {setup.kind} is set up: its parts, filters and order. Whoever gets it can add it to their own {setup.kind}s, where it shows their listening. None of your numbers are in it.
        </p>
      </div>
    );
  return null;
}

function WithPeople({ target, onDone, onBusy }: { target: ShareTarget; onDone: () => void; onBusy: (busy: boolean) => void }) {
  const queryClient = useQueryClient();
  const noRun = target.kind === "report" && !target.runId;
  const [what, setWhat] = useState<What>(noRun ? "setup" : "numbers");
  const [who, setWho] = useState(NOBODY);
  const [until, setUntil] = useState<Until>({ choice: FOREVER, day: "" });
  const [title, setTitle] = useState("");
  const [tried, setTried] = useState(false);
  const settled = useDebouncedValue(title.trim(), PAUSE);
  const ask = shareAsk(target, what, settled);
  const roles = useQuery({ queryKey: sharingKeys.shares, queryFn: () => sharesApi.list() });
  const preview = useQuery({ queryKey: sharingKeys.sharePreview(ask), queryFn: () => sharesApi.preview(ask), retry: retryBusy, retryDelay: busyDelay, placeholderData: keepPreviousData, staleTime: 30_000 });
  const ends = untilInstant(until);
  const missing = !hasRecipients(who) ? "Choose with whom." : ends === undefined ? "Choose the last day." : null;
  const share = useMutation({
    mutationFn: () => sharesApi.create({ ...ask, ...asInput(who), expires_at: ends ?? null, digest: preview.data?.digest }),
    onMutate: () => onBusy(true),
    onSettled: () => onBusy(false),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sharingKeys.shares });
      toast.success(`Shared. They’ll find it in Insights under “Shared with me”.`);
      onDone();
    },
    onError: (error) => {
      if (hasChanged(error)) void preview.refetch();
    },
  });
  const stale = preview.isFetching || title.trim() !== settled;
  const problems = preview.data?.problems ?? [];
  return (
    <div className="grid min-w-0 gap-5 pt-3">
      <div className="grid gap-5 sm:grid-cols-2">
        <RecipientPicker value={who} onChange={setWho} roles={roles.data?.roles ?? []} />
        <div className="grid content-start gap-4">
          {canShareSetup(target) && (
            <Choice
              label="What they get"
              value={what}
              onChange={setWhat}
              options={[
                { value: "numbers", label: target.kind === "report" ? "This report" : "The dashboard as it is now", detail: noRun ? "It hasn’t been made yet. Run it first." : "With your numbers. Later changes aren’t shared.", disabled: noRun },
                { value: "setup", label: "Only its setup", detail: "To use with their own listening. Without your numbers." },
              ]}
            />
          )}
          <UntilField value={until} onChange={setUntil} forever />
          <FormField label="Title they see" optional>
            {(c) => <Input {...c} value={title} maxLength={200} placeholder={preview.data && !settled ? preview.data.title : undefined} onChange={(e) => setTitle(e.target.value)} autoComplete="off" />}
          </FormField>
        </div>
      </div>
      <Preview title="What they’ll see" query={preview}>
        {preview.data && (
          <>
            <p className="text-sm text-pretty text-muted-foreground">{what === "setup" ? "" : "Names of music someone has no access to are left out for them. "}They open it signed in, and nobody is notified.</p>
            <ShareContentView preview={preview.data} target={target} />
          </>
        )}
      </Preview>
      {preview.data && (
        <>
          <Problems problems={problems} />
          <NotPart items={preview.data.left_out} />
          {what !== "setup" && <InNoNumber hidden={preview.data.hidden} />}
          {preview.data.permissions.length > 0 && <p className="text-sm text-pretty text-muted-foreground">It has numbers about the server, so it can only be shared with people who may see those.</p>}
        </>
      )}
      {hasChanged(share.error) && <ChangedNote />}
      {share.isError && !hasChanged(share.error) && <ErrorState error={share.error} title="Couldn’t share it" />}
      <Actions error={tried ? missing : null}>
        <Button
          disabled={share.isPending || stale || !preview.data || preview.isError || problems.length > 0}
          onClick={() => {
            setTried(true);
            if (!missing) share.mutate();
          }}
          data-testid="share-submit"
        >
          <Share2 aria-hidden /> {share.isPending ? "Sharing…" : "Share"}
        </Button>
      </Actions>
    </div>
  );
}

function Actions({ error, children }: { error?: string | null; children: ReactNode }) {
  return (
    <DialogFooter className="items-center">
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {children}
    </DialogFooter>
  );
}

// --- with a link -----------------------------------------------------------------------------------------------------------------------

interface LinkOptions {
  mode: LinkMode;
  delay: number;
  imported: boolean;
  name: boolean;
}

/** The address of a new link. It's shown this once: the server keeps only what it needs to recognize it. */
export function NewAddress({ link, url, onDone }: { link: InsightsLink; url: string; onDone: () => void }) {
  const field = useRef<HTMLInputElement>(null);
  const address = `${window.location.origin}${url}`;
  return (
    <div className="grid gap-4 pt-3" data-testid="share-link-made">
      <div className="grid gap-1" role="status">
        <p className="font-medium">The link works now</p>
        <p className="text-sm text-pretty text-muted-foreground">Copy it before you close this: it can’t be shown again. Everybody who has it can open it without an account, until {formatDate(link.expires_at)} or until you stop it.</p>
      </div>
      <FormField label={`Address of “${linkName(link)}”`}>
        {(c) => (
          <div className="flex flex-wrap gap-2 sm:flex-nowrap">
            <Input {...c} ref={field} readOnly value={address} onFocus={(e) => e.currentTarget.select()} className="min-w-0 flex-1 font-mono text-xs" data-testid="share-link-address" />
            <CopyButton value={address} label="Copy" />
          </div>
        )}
      </FormField>
      <DialogFooter>
        <Button onClick={onDone}>Done</Button>
      </DialogFooter>
    </div>
  );
}

function WithLink({ target, onDone, onBusy }: { target: ShareTarget; onDone: () => void; onBusy: (busy: boolean) => void }) {
  const queryClient = useQueryClient();
  const links = useQuery({ queryKey: sharingKeys.links, queryFn: () => linksApi.list() });
  const canBeLive = target.kind === "card" && target.card.kind !== "achievement";
  const noRun = target.kind === "report" && !target.runId;
  const [options, setOptions] = useState<LinkOptions>({ mode: "snapshot", delay: 1, imported: false, name: false });
  const [until, setUntil] = useState<Until>({ choice: "30", day: "" });
  const [label, setLabel] = useState("");
  const [tried, setTried] = useState(false);
  const set = (changes: Partial<LinkOptions>) => setOptions((o) => ({ ...o, ...changes }));
  const ask = linkAsk(target, options);
  const settled = useDebouncedValue(ask, PAUSE);
  const stillTyping = JSON.stringify(settled) !== JSON.stringify(ask);
  const on = links.data?.available === true && !noRun;
  const preview = useQuery({ queryKey: sharingKeys.linkPreview(settled), queryFn: () => linksApi.preview(settled), enabled: on, retry: retryBusy, retryDelay: busyDelay, placeholderData: keepPreviousData, staleTime: 30_000 });
  const picture = useLinkPicture(settled, on && Boolean(preview.data?.page.card?.content));
  const src = useObjectUrl(picture.data?.blob);
  const ends = untilInstant(until, links.data?.max_days);
  const missing = ends === undefined ? "Choose the last day." : null;
  const make = useMutation({
    mutationFn: () => linksApi.create({ ...ask, label: label.trim(), expires_at: ends, digest: preview.data?.digest }),
    onMutate: () => onBusy(true),
    onSettled: () => onBusy(false),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: sharingKeys.links }),
    onError: (error) => {
      if (hasChanged(error)) void preview.refetch();
    },
  });

  if (make.data) return <NewAddress link={make.data.link} url={make.data.url} onDone={onDone} />;
  if (links.isPending)
    return (
      <div className="pt-3" role="status" aria-label="Loading links">
        <Skeleton className="h-48 rounded-xl" aria-hidden />
      </div>
    );
  if (links.isError) return <ErrorState className="mt-3" error={links.error} title="Couldn’t load your links" onRetry={() => void links.refetch()} />;
  if (!links.data.available || noRun)
    return (
      <div className="grid gap-1 pt-3 text-sm" data-testid="share-link-unavailable">
        <p className="font-medium">A link can’t be made now</p>
        <p className="text-pretty text-muted-foreground">{noRun ? "This report hasn’t been made yet. Run it first, then share it." : links.data.reason}</p>
      </div>
    );
  const problems = preview.data?.problems ?? [];
  return (
    <div className="grid min-w-0 gap-5 pt-3">
      <div className="grid gap-5 sm:grid-cols-2">
        <div className="grid content-start gap-4">
          {canBeLive ? (
            <Choice
              label="What the link shows"
              value={options.mode}
              onChange={(mode) => set({ mode })}
              options={[
                { value: "snapshot", label: "The card as it is now", detail: "Its numbers stay the same." },
                { value: "live", label: "The card, kept up to date", detail: options.delay === 0 ? "Counted again at most once an hour." : "Counted again once a day." },
              ]}
            />
          ) : (
            <div className="grid gap-1 text-sm">
              <p className="font-medium">What the link shows</p>
              <p className="text-pretty text-muted-foreground">The {NOUN[target.kind]} as it is now. Its numbers stay the same.</p>
            </div>
          )}
          <DelayField value={options.delay} onChange={(delay) => set({ delay })} hint="So nobody can follow what you’re playing now." />
        </div>
        <div className="grid content-start gap-4">
          <UntilField value={until} onChange={setUntil} maxDays={links.data.max_days} />
          <FormField label="Name for your list" optional hint="Only you see it.">
            {(c) => <Input {...c} value={label} maxLength={120} onChange={(e) => setLabel(e.target.value)} autoComplete="off" />}
          </FormField>
        </div>
      </div>
      <div className="divide-y border-y">
        <SwitchRow title="Show my name" description="Your display name stands on the page, never the name you sign in with." control={(c) => <Switch {...c} checked={options.name} onCheckedChange={(name) => set({ name })} />} />
        <SwitchRow title="Count imported history" description="Also what you listened to elsewhere and imported." control={(c) => <Switch {...c} checked={options.imported} onCheckedChange={(imported) => set({ imported })} />} />
      </div>
      <Preview title="What the page shows" query={preview}>
        {preview.data && (
          <>
            <div className="grid gap-0.5">
              <p className="font-semibold break-words" dir="auto">
                {linkPageTitle(preview.data.page)}
              </p>
              {linkPageAbout(preview.data.page) && <p className="text-sm text-muted-foreground">{linkPageAbout(preview.data.page)}</p>}
            </div>
            <LinkPageBody page={preview.data.page} picture={src} busy={picture.isFetching} problem={picture.isError ? errorMessage(picture.error, "Couldn’t draw it.") : undefined} level={3} />
          </>
        )}
      </Preview>
      {preview.data && (
        <>
          <Problems problems={problems} />
          <NotPart items={preview.data.left_out} />
          <InNoNumber hidden={preview.data.hidden} />
        </>
      )}
      {hasChanged(make.error) && <ChangedNote />}
      {make.isError && !hasChanged(make.error) && <ErrorState error={make.error} title="Couldn’t make the link" />}
      <Actions error={tried ? missing : null}>
        <Button
          disabled={make.isPending || stillTyping || preview.isFetching || !preview.data || preview.isError || problems.length > 0}
          onClick={() => {
            setTried(true);
            if (!missing) make.mutate();
          }}
          data-testid="share-link-submit"
        >
          <Link2 aria-hidden /> {make.isPending ? "Making the link…" : "Make the link"}
        </Button>
      </Actions>
    </div>
  );
}

// --- the dialog ------------------------------------------------------------------------------------------------------------------------

export interface ShareDialogProps {
  target: ShareTarget;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function ShareDialog({ target, open, onOpenChange }: ShareDialogProps) {
  const [busy, setBusy] = useState(false);
  return (
    <Dialog open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-3xl" data-testid="insights-share-dialog">
        {open && (
          <>
            <DialogHeader>
              <DialogTitle className="break-words" dir="auto">
                Share “{target.name}”
              </DialogTitle>
              <DialogDescription>
                You can stop sharing at any time: your shares and links are in Insights under{" "}
                <Link href="/insights/shared?view=sharing" className="underline underline-offset-4">
                  Shared
                </Link>
                .
              </DialogDescription>
            </DialogHeader>
            {target.kind === "card" && target.card.hide === false && (
              <p className="rounded-lg border bg-muted/40 p-3 text-sm text-pretty" role="note">
                Your card counts what you hide from others. Nobody else gets those numbers: what you share is counted without them.
              </p>
            )}
            <Tabs defaultValue="people" className="min-w-0">
              <TabsList className="w-full sm:w-fit">
                <TabsTrigger value="people" className="min-h-8 px-3">
                  With people here
                </TabsTrigger>
                <TabsTrigger value="link" className="min-h-8 px-3" data-testid="share-link-tab">
                  With a link
                </TabsTrigger>
              </TabsList>
              <TabsContent value="people" className="min-w-0">
                <WithPeople target={target} onDone={() => onOpenChange(false)} onBusy={setBusy} />
              </TabsContent>
              <TabsContent value="link" className="min-w-0">
                <WithLink target={target} onDone={() => onOpenChange(false)} onBusy={setBusy} />
              </TabsContent>
            </Tabs>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function ShareButton({ target, label = "Share", variant = "outline", size = "default" }: { target: ShareTarget; label?: string; variant?: "outline" | "ghost" | "default"; size?: "default" | "sm" }) {
  const [open, setOpen] = useState(false);
  if (!useInsightsStatus().data?.can_create) return null;
  return (
    <>
      <Button variant={variant} size={size} onClick={() => setOpen(true)} data-testid="insights-share">
        <Share2 aria-hidden /> {label}
      </Button>
      {open && <ShareDialog target={target} open={open} onOpenChange={setOpen} />}
    </>
  );
}
