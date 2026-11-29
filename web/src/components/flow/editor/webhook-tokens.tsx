"use client";

import { KeyRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import type { FlowWebhookToken } from "@/lib/flow/types";

/**
 * The server answers with a path (`/api/v1/flow/hooks/<token>`) when it doesn't know its public address
 * (SONARA_PUBLIC_URL); this page's address is where it's reached, so the path is shown from there.
 */
export function webhookAddress(url: string, origin: string): string {
  try {
    return new URL(url, origin).toString();
  } catch {
    return url;
  }
}

/**
 * The secret addresses of webhook triggers, right after publishing (or making a new one). The server keeps only a hash
 * of each token, so this is the one time they can be copied.
 */
export function WebhookTokensDialog({ tokens, labels, onClose }: { tokens: FlowWebhookToken[]; labels: Readonly<Record<string, string>>; onClose: () => void }) {
  const origin = typeof window === "undefined" ? "http://localhost" : window.location.origin;
  return (
    <Dialog open={tokens.length > 0} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-xl" data-testid="flow-webhook-tokens">
        <DialogHeader>
          <DialogTitle>{tokens.length === 1 ? "Webhook address" : "Webhook addresses"}</DialogTitle>
          <DialogDescription>
            Send a POST with a JSON body (up to 64 KB) to start the workflow; the body becomes <code className="font-mono">trigger.body</code>. Copy the address now: it
            won’t be shown again. If it’s lost or leaked, make a new one from the trigger’s settings (the old one then stops working).
          </DialogDescription>
        </DialogHeader>
        <ul className="grid gap-3">
          {tokens.map((t) => {
            const address = webhookAddress(t.url, origin);
            return (
              <li key={t.node_id} className="grid gap-2 rounded-xl border bg-muted/40 p-3" data-testid="flow-webhook-token" data-node-id={t.node_id}>
                <p className="flex items-center gap-1.5 text-sm font-medium">
                  <KeyRound className="size-3.5 text-muted-foreground" aria-hidden />
                  {labels[t.node_id] ?? t.node_id}
                </p>
                <div className="flex min-w-0 items-center gap-2">
                  <code className="min-w-0 flex-1 font-mono text-xs break-all" data-testid="flow-webhook-url">
                    {address}
                  </code>
                  <CopyButton value={address} label="Copy" />
                </div>
              </li>
            );
          })}
        </ul>
        <DialogFooter>
          <Button type="button" onClick={onClose}>
            I’ve copied it
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
