"use client";

/**
 * Sonara Insights (Phase 43, 58.51): `/insights/settings/modules`: what installed modules add to Insights. What is about a
 * person is off until they turn it on, one by one, with the totals they tick; what is about the library or the server is the
 * administrator's choice. Linked from Insights' settings and from widgets that need it.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, EllipsisVertical, PowerOff, Puzzle, RefreshCw, SlidersHorizontal } from "lucide-react";
import Link from "next/link";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { insightsOff } from "@/lib/insights/api";
import { INSIGHTS_SETTINGS, insightsPageBuilt } from "@/lib/insights/nav";
import { extensionsApi } from "@/lib/insights/w4/api";
import type { InsightsExtension } from "@/lib/insights/w4/types";
import { extensionChanged, isAwaited, useExtensions } from "@/lib/insights/w4/use-extensions";
import { formatDateTime } from "@/lib/utils/format";
import { MODULES_PAGE } from "../dashboards/widget-body";
import { InsightsOff } from "../parts";
import { AllowDialog, ContentDialog, TurnOffDialog } from "./extension-dialogs";

const LINK = "rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";

/** Where one finds it once it can be used. */
function whereItIs({ kind, personal, computed_at: answered }: InsightsExtension): string | null {
  switch (kind) {
    case "metric":
      return `In a widget: “A question” about “${personal ? "Numbers from modules" : "Numbers about the server from modules"}”.`;
    case "dimension":
      return answered ? "In a widget: “A question” about “Listening by labels from modules” or “Library by labels from modules”." : "No labels yet. Sonara asks the module about the library’s tracks in the background.";
    case "widget":
    case "report":
      return "In dashboards and reports: “Add a widget”, “From a module”.";
    case "export":
      return "Where you save something as a file.";
    case "billing":
      return insightsPageBuilt("costs") ? "On the Costs page, beside Sonara’s estimates." : null;
  }
}

/** What it has of the person's: only for what is on. */
function has(e: InsightsExtension): string {
  if (e.kind === "export") return "Gets what is in the files you save this way.";
  const names = e.inputs.filter((i) => e.chosen_inputs.includes(i.id)).map((i) => i.label);
  return names.length ? `Gets: ${names.join(", ")}.` : "Gets no numbers of yours.";
}

export function ExtensionsPage() {
  const list = useExtensions();
  const admin = hasPermission(useCurrentUser(), "system.manage");
  const off = insightsOff(list.error);
  if (off) return <InsightsOff by={off} />;
  const items = list.data?.items ?? [];
  const modules = [...new Map(items.map((e) => [e.module_id, e.module_name]))];
  return (
    <div className="grid min-w-0 content-start gap-5" data-testid="extensions-page">
      <div className="grid gap-1">
        <Link href={INSIGHTS_SETTINGS} className="flex w-fit items-center gap-1.5 rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
          <ArrowLeft className="size-4" aria-hidden /> Settings
        </Link>
        <h2 className="text-xl font-semibold tracking-tight">From modules</h2>
        <p className="max-w-prose text-sm text-pretty text-muted-foreground">
          Modules can add numbers, charts and file formats to Insights, always marked with the module’s name. What is about you is off until you turn it on, and you choose what the module gets for it.
        </p>
      </div>
      {list.isPending ? (
        <LoadingRegion label="Loading what modules add">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : !list.data ? (
        <ErrorState error={list.error} title="Couldn’t load what modules add" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Puzzle}
          title="No module adds anything to Insights"
          description={admin ? "Modules that do say so in the directory." : "An administrator can install modules that do."}
          action={
            admin ? (
              <Button asChild variant="outline">
                <Link href="/settings/modules?tab=directory">Open the directory</Link>
              </Button>
            ) : undefined
          }
        />
      ) : (
        modules.map(([id, name]) => <Module key={id} id={id} name={name} items={items.filter((e) => e.module_id === id)} admin={admin} />)
      )}
    </div>
  );
}

function Module({ id, name, items, admin }: { id: string; name: string; items: readonly InsightsExtension[]; admin: boolean }) {
  const heading = useId();
  const problem = items.find((e) => !e.available)?.problem;
  return (
    <section aria-labelledby={heading} className="grid min-w-0 gap-2">
      <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
        <h3 id={heading} className="min-w-0 text-base font-semibold tracking-tight break-words" dir="auto">
          {name}
        </h3>
        {admin && (
          <Link href={`/settings/modules/${encodeURIComponent(id)}`} className="rounded-sm text-sm text-muted-foreground underline underline-offset-4 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
            About the module
          </Link>
        )}
      </div>
      {problem && (
        <p className="flex items-start gap-1.5 text-sm text-pretty text-muted-foreground" data-testid="extension-problem">
          <PowerOff className="mt-0.5 size-4 shrink-0" aria-hidden />
          {problem === "disabled" ? "This module is turned off, so it isn’t asked." : "This module lacks a permission it needs, so it isn’t asked."}
          {!admin && " An administrator can change that."}
        </p>
      )}
      <ul className="divide-y rounded-2xl border">
        {items.map((e) => (
          <Row key={e.id} extension={e} />
        ))}
      </ul>
    </section>
  );
}

function Row({ extension: e }: { extension: InsightsExtension }) {
  const client = useQueryClient();
  const row = useRef<HTMLLIElement>(null);
  const [open, setOpen] = useState<"allow" | "off" | "content" | null>(null);
  const close = () => setOpen(null);
  // The button that opened it may have made room for another one: then the row's first
  const back = (event: Event) => {
    event.preventDefault();
    requestAnimationFrame(() => row.current?.querySelector<HTMLElement>(open === "content" ? "[data-show]" : "[data-change]")?.focus());
  };
  const again = useMutation({
    mutationFn: () => extensionsApi.refresh(e.module_id, e.key),
    onSuccess: async () => {
      await extensionChanged(client, e.id, {});
      toast.success(`${e.module_name} is asked again`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t ask it again.")),
  });
  const mine = e.personal && e.allowed;
  const usable = e.available && (mine || !e.personal);
  const shows = usable && (e.kind === "widget" || e.kind === "report");
  const changes = e.available && (e.inputs.length > 0 || Object.keys(e.fields).length > 0);
  const asks = e.can_refresh && usable && (e.kind === "metric" || e.kind === "dimension" || e.kind === "billing");
  const where = usable ? whereItIs(e) : null;
  return (
    <li ref={row} className="grid min-w-0 gap-2 p-4" data-testid="extension" data-key={e.key}>
      <div className="flex min-w-0 flex-wrap items-start gap-x-3 gap-y-2">
        <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
          <p className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <span className="min-w-0 font-medium break-words" dir="auto">
              {e.label}
            </span>
            {mine && <ToneBadge tone="good">On</ToneBadge>}
          </p>
          <p className="text-sm text-pretty text-muted-foreground">
            {e.kind_label}
            {e.description && (
              <>
                . <span dir="auto">{e.description}</span>
              </>
            )}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {shows && (
            <Button variant="outline" size="sm" onClick={() => setOpen("content")} aria-label={`Show “${e.label}”`} data-show="">
              Show
            </Button>
          )}
          {e.personal && !e.allowed && e.available && (
            <Button variant="outline" size="sm" onClick={() => setOpen("allow")} aria-label={`Turn on “${e.label}”`} data-change="" data-testid="extension-on">
              Turn on
            </Button>
          )}
          {(mine || asks) && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="icon-sm" className="text-muted-foreground" aria-label={`More about “${e.label}”`} data-change="" data-testid="extension-menu">
                  <EllipsisVertical aria-hidden />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-56">
                {mine && changes && (
                  <DropdownMenuItem onSelect={() => setOpen("allow")}>
                    <SlidersHorizontal aria-hidden /> Change what it gets
                  </DropdownMenuItem>
                )}
                {asks && (
                  <DropdownMenuItem onSelect={() => again.mutate()} disabled={again.isPending}>
                    <RefreshCw aria-hidden /> Ask again
                  </DropdownMenuItem>
                )}
                {mine && (
                  <DropdownMenuItem onSelect={() => setOpen("off")}>
                    <PowerOff aria-hidden /> Turn off
                  </DropdownMenuItem>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </div>
      </div>
      <ul className="grid gap-1 text-sm text-pretty text-muted-foreground empty:hidden">
        {mine && <li>{has(e)}</li>}
        {!e.personal && <li>{e.kind === "dimension" ? "About the library’s tracks, not about you." : "About this server, not about you."}</li>}
        {where && <li>{where}</li>}
        {isAwaited(e) ? (
          <li>
            <span role="status">Waiting for the first answer…</span>
          </li>
        ) : (
          e.computed_at && <li>Last answer {formatDateTime(e.computed_at)}.</li>
        )}
        {e.warning && (
          <li className="flex items-start gap-1.5 text-foreground">
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
            {e.warning.message}
          </li>
        )}
      </ul>
      {open === "allow" && <AllowDialog extension={e} onClose={close} onCloseAutoFocus={back} />}
      {open === "off" && <TurnOffDialog extension={e} onClose={close} onCloseAutoFocus={back} />}
      {open === "content" && <ContentDialog extension={e} onClose={close} onCloseAutoFocus={back} />}
    </li>
  );
}

/** In Insights' settings, once a module adds something: how many are on, and the way there. */
export function ModulesSection() {
  const heading = useId();
  const items = useExtensions().data?.items.filter((e) => e.personal || e.available) ?? [];
  if (items.length === 0) return null;
  const on = items.filter((e) => e.personal && e.allowed).length;
  const names = [...new Set(items.map((e) => e.module_name))];
  return (
    <section aria-labelledby={heading} className="grid min-w-0 gap-3 rounded-2xl border border-border/70 bg-muted/20 p-4 sm:p-5" data-testid="insights-modules">
      <div className="grid gap-0.5">
        <h3 id={heading} className="text-base font-semibold tracking-tight">
          From modules
        </h3>
        <p className="text-sm text-pretty text-muted-foreground">
          {names.length === 1 ? `${names[0]} adds` : `${names.length} modules add`} to Insights. {on === 0 ? "None of them gets anything of yours." : on === 1 ? "You turned on one part that is about you." : `You turned on ${on} parts that are about you.`}
        </p>
      </div>
      <Link href={MODULES_PAGE} className={`${LINK} w-fit text-sm`}>
        What modules add, and what they get
      </Link>
    </section>
  );
}
