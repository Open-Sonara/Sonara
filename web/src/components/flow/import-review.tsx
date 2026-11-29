"use client";

import { Check, Globe, KeyRound, Puzzle, Settings2, ShieldAlert, X } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import type { User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import type { FlowGraph, FlowImportReview } from "@/lib/flow/types";

function Section({ icon: Icon, title, description, children, testId }: { icon: typeof Check; title: string; description?: string; children: ReactNode; testId: string }) {
  return (
    <section className="grid gap-1.5" data-testid={testId}>
      <h3 className="flex items-center gap-2 text-sm font-semibold">
        <Icon className="size-4 text-muted-foreground" aria-hidden /> {title}
      </h3>
      {description && <p className="text-xs text-muted-foreground text-pretty">{description}</p>}
      {children}
    </section>
  );
}

/** A node's name for people: its label, else its type, else its id. */
function nodeName(graph: FlowGraph | null | undefined, nodeId: string): string {
  const node = graph?.nodes.find((n) => n.id === nodeId);
  return node?.label || node?.type || nodeId;
}

/**
 * What an imported workflow needs before it can run: the permissions it uses, what it changes for good, what it
 * sends out, missing modules, and the fields that have to be chosen again (secrets and stored ids aren't exported).
 */
export function ImportReview({ review, graph, user }: { review: FlowImportReview; graph?: FlowGraph | null; user: Pick<User, "permissions"> }) {
  const admin = hasPermission(user, "system.manage");
  const nothing =
    review.permissions.length === 0 && review.destructive.length === 0 && review.external.length === 0 && review.modules_missing.length === 0 && review.needs_setup.length === 0;
  return (
    <div className="grid gap-4" data-testid="flow-import-review">
      {nothing && <p className="text-sm text-muted-foreground">Nothing in it needs special attention. It’s still off until you review, publish and enable it.</p>}
      {review.permissions.length > 0 && (
        <Section icon={KeyRound} title="Permissions it uses" description="It acts with your permissions. Steps that need one you don’t have fail when they run." testId="review-permissions">
          <ul className="flex flex-wrap gap-1.5">
            {review.permissions.map((p) => {
              const has = user.permissions?.includes(p);
              return (
                <li key={p} className="inline-flex items-center gap-1 rounded-full border bg-background/40 px-2 py-0.5 font-mono text-xs" data-has={has ? "yes" : "no"}>
                  {has ? <Check className="size-3 text-success" aria-hidden /> : <X className="size-3 text-destructive" aria-hidden />}
                  {p}
                  <span className="sr-only">{has ? "(you have it)" : "(you don’t have it)"}</span>
                </li>
              );
            })}
          </ul>
        </Section>
      )}
      {review.destructive.length > 0 && (
        <Section icon={ShieldAlert} title="Changes it can’t undo" description="Their “permanently delete”-style options were turned off on import. Turn them on in the editor only if you mean it." testId="review-destructive">
          <ul className="grid gap-1 text-sm">
            {review.destructive.map((d) => (
              <li key={d.node_id} className="rounded-lg border border-destructive/30 bg-destructive/5 px-2.5 py-1.5">
                <span className="font-medium">{d.label || nodeName(graph, d.node_id)}</span>
                {d.message && <span className="text-muted-foreground"> · {d.message}</span>}
              </li>
            ))}
          </ul>
        </Section>
      )}
      {review.external.length > 0 && (
        <Section icon={Globe} title="What it sends outside Sonara" description="Webhooks and other calls to services on the internet." testId="review-external">
          <ul className="grid gap-1 text-sm">
            {review.external.map((d) => (
              <li key={d.node_id} className="rounded-lg border bg-background/40 px-2.5 py-1.5">
                <span className="font-medium">{d.label || nodeName(graph, d.node_id)}</span>
                {d.message && <span className="text-muted-foreground"> · {d.message}</span>}
              </li>
            ))}
          </ul>
        </Section>
      )}
      {review.modules_missing.length > 0 && (
        <Section
          icon={Puzzle}
          title="Modules it needs that aren’t installed or enabled"
          description="Steps from these modules can’t run, and the workflow can’t be published, until the modules are installed and enabled."
          testId="review-modules"
        >
          <ul className="grid gap-1 text-sm">
            {review.modules_missing.map((m) => (
              <li key={m.id} className="font-mono text-xs">
                {m.id} {m.version}
              </li>
            ))}
          </ul>
          {admin ? (
            <Link href="/settings/modules" className="text-sm font-medium underline underline-offset-4">
              Open modules
            </Link>
          ) : (
            <p className="text-xs text-muted-foreground">Ask an administrator to install them.</p>
          )}
        </Section>
      )}
      {review.needs_setup.length > 0 && (
        <Section icon={Settings2} title="Fields to fill in again" description="Secrets, webhooks, devices and playlists aren’t part of exported files. Choose yours in the editor." testId="review-setup">
          <ul className="grid gap-1 text-sm">
            {review.needs_setup.map((f) => (
              <li key={`${f.node_id}:${f.field}`}>
                <span className="font-medium">{nodeName(graph, f.node_id)}</span> <span className="text-muted-foreground">→ {f.field}</span>
              </li>
            ))}
          </ul>
        </Section>
      )}
    </div>
  );
}
