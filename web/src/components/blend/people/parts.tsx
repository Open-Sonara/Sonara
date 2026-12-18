"use client";

/**
 * Sonara Blend (Phase 42), W1: small pieces of W1's pages: a titled section, a switch row, what a page says while this
 * browser is offline, while a Blend is archived or ended, and to somebody who may not change something.
 */
import { Archive, Lock, WifiOff } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useId } from "react";
import { SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { blendHref } from "@/lib/blend/nav";
import type { BlendDetail } from "@/lib/blend/types";
import { cn } from "@/lib/utils";
import { formatDate } from "@/lib/utils/format";
import { selectOffline, useOfflineStore } from "@/stores/offline-store";

/** Whether this browser can't reach the network now (then nothing can be saved). */
export function useOffline(): boolean {
  return useOfflineStore(selectOffline);
}

/** Said once on a page while offline; buttons that save are turned off meanwhile. */
export function OfflineNote({ what = "Changes" }: { what?: string }) {
  const offline = useOffline();
  if (!offline) return null;
  return (
    <p role="status" className="flex items-start gap-2 rounded-lg border border-dashed p-3 text-sm text-muted-foreground" data-testid="blend-offline">
      <WifiOff className="mt-0.5 size-4 shrink-0" aria-hidden />
      <span>You’re offline. {what} can’t be saved until you’re back online.</span>
    </p>
  );
}

/** Whether nothing can change in this Blend now. */
export function isClosed(blend: Pick<BlendDetail, "status">): boolean {
  return blend.status === "archived" || blend.status === "expired";
}

/** What an archived or ended Blend's pages say (nothing when it's open). */
export function ArchivedNote({ blend, children }: { blend: BlendDetail; children?: ReactNode }) {
  if (!isClosed(blend)) return null;
  const ended = blend.status === "expired";
  return (
    <div className="flex items-start gap-2 rounded-lg border bg-muted/40 p-3 text-sm" role="note" data-testid="blend-archived">
      <Archive className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
      <div className="grid gap-1">
        <p>
          {ended ? `This Blend ended${blend.expires_at ? ` on ${formatDate(blend.expires_at)}` : ""}.` : `This Blend is archived${blend.archived_at ? ` since ${formatDate(blend.archived_at)}` : ""}.`} Nothing in it
          changes until {blend.access.delete ? "you restore it" : "the owner restores it"}.
        </p>
        {blend.access.delete && (
          <Link href={blendHref(blend.id, "/settings")} className="w-fit rounded-sm font-medium underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            Restore it in Settings
          </Link>
        )}
        {children}
      </div>
    </div>
  );
}

/** For somebody who may not change what a page shows: why, and whom to ask. */
export function NotAllowed({ children }: { children: ReactNode }) {
  return (
    <p className="flex items-start gap-2 text-sm text-muted-foreground" data-testid="blend-not-allowed">
      <Lock className="mt-0.5 size-4 shrink-0" aria-hidden />
      <span>{children}</span>
    </p>
  );
}

/** A titled part of a page. */
export function Section({ title, description, children, testId, className, actions }: { title: string; description?: ReactNode; children: ReactNode; testId?: string; className?: string; actions?: ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className={cn("grid min-w-0 gap-3 rounded-2xl border border-border/70 bg-muted/20 p-4 sm:p-5", className)} data-testid={testId}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <h2 id={id} className="text-base font-semibold tracking-tight">
            {title}
          </h2>
          {description && <div className="text-sm text-pretty text-muted-foreground">{description}</div>}
        </div>
        {actions}
      </div>
      {children}
    </section>
  );
}

/** A switch with its title and what it does. */
export function Toggle({ title, description, checked, onChange, disabled, testId }: { title: ReactNode; description?: ReactNode; checked: boolean; onChange: (value: boolean) => void; disabled?: boolean; testId?: string }) {
  return <SwitchRow className="py-1.5" title={title} description={description} disabled={disabled} control={(props) => <Switch {...props} checked={checked} onCheckedChange={onChange} disabled={disabled} data-testid={testId} />} />;
}

/**
 * For a dialog's `onCloseAutoFocus`: focus goes to the first of `places` still in the page. Radix gives focus back only to
 * a dialog's own trigger, and these dialogs open from ordinary buttons and menu items, so without this it lands on the
 * page's start. The places are read in the handler, once the dialog has closed: a button that went away with what the
 * dialog did hands on to the next, and one that took its place (Archive, then Restore) is found.
 */
export function focusInstead(event: Event, ...places: (HTMLElement | null | undefined)[]): void {
  const place = places.find((element) => element?.isConnected);
  if (!place) return;
  event.preventDefault();
  place.focus();
}

/** "1 person", "3 people". */
export function peopleCount(n: number): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? "person" : "people"}`;
}
