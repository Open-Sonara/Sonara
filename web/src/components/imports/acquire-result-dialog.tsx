"use client";

import Link from "next/link";
import { ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import type { AcquireResult } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";

/** Outcome of "Download unmatched": what was queued, already present, or not authorized. */
export function AcquireResultDialog({ result, onOpenChange }: { result: AcquireResult | null; onOpenChange: (open: boolean) => void }) {
  const { user } = useAuth();
  const canManage = hasPermission(user, "acquisition.manage");
  return (
    <Dialog open={Boolean(result)} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        {result && (
          <>
            <DialogHeader>
              <DialogTitle>Download request sent</DialogTitle>
              <DialogDescription>Here’s what happened with the tracks you asked for.</DialogDescription>
            </DialogHeader>
            <dl className="grid grid-cols-3 gap-px overflow-hidden rounded-xl border bg-border text-center" data-testid="acquire-result">
              {[
                ["Queued", result.queued],
                ["Already in library", result.already_present],
                ["Not authorized", result.not_authorized],
              ].map(([label, value]) => (
                <div key={label} className="grid gap-0.5 bg-card px-2 py-3">
                  <dt className="text-xs text-muted-foreground">{label}</dt>
                  <dd className="text-xl font-semibold tabular-nums">{value}</dd>
                </div>
              ))}
            </dl>
            {result.not_authorized > 0 && (
              <div className="flex items-start gap-2.5 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm">
                <ShieldAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
                <p>
                  Sonara only downloads from sources an administrator has authorized. To get the remaining tracks, the playlist or channel
                  needs to be authorized{" "}
                  {canManage ? (
                    <>
                      in{" "}
                      <Link href="/settings/acquisition" className="font-medium underline-offset-4 hover:underline" onClick={() => onOpenChange(false)}>
                        Settings → Acquisition
                      </Link>
                      .
                    </>
                  ) : (
                    "by an administrator."
                  )}
                </p>
              </div>
            )}
            <DialogFooter>
              {result.queued > 0 && (
                <Button asChild variant="outline">
                  <Link href="/downloads" onClick={() => onOpenChange(false)}>
                    View downloads
                  </Link>
                </Button>
              )}
              <Button onClick={() => onOpenChange(false)}>Done</Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
