"use client";

import Link from "next/link";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { importsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { PlaylistImport } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { hasOwnSources } from "@/lib/imports/find";
import { sourceLabel, type MatchThresholds } from "@/lib/imports/match-explain";

const OWN_SOURCE_NAMES: Record<string, string> = { jamendo: "Jamendo", internet_archive: "the Internet Archive", soundcloud: "SoundCloud", feed: "a feed" };

export function FindOnYoutubeDialog({
  item,
  selectedIds,
  thresholds,
  open,
  onOpenChange,
  onStarted,
}: {
  item: PlaylistImport;
  selectedIds: string[];
  thresholds: MatchThresholds;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onStarted: () => void;
}) {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const canAcquire = hasPermission(user, "acquisition.request");
  const canManage = hasPermission(user, "acquisition.manage");
  const missing = item.unmatched + item.review;
  const [scope, setScope] = useState(selectedIds.length > 0 ? "selected" : "all");
  const [download, setDownload] = useState(canAcquire);
  // Jamendo, Internet Archive, SoundCloud and feed imports carry their own files: their source is listed, YouTube isn't searched.
  const own = hasOwnSources(item.source_type);

  const find = useMutation({
    mutationFn: () =>
      importsApi.find(item.id, {
        ...(scope === "selected" ? { entry_ids: selectedIds } : { all_unmatched: true }),
        download: canAcquire && download,
      }),
    onSuccess: (result) => {
      queryClient.setQueryData(queryKeys.importDetail(item.id), result.import);
      void queryClient.invalidateQueries({ queryKey: queryKeys.imports });
      toast.success(`${own ? "Finding sources for" : "Searching YouTube for"} ${result.searching.toLocaleString()} track${result.searching === 1 ? "" : "s"}`);
      onStarted();
      onOpenChange(false);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start the search.")),
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{own ? "Find sources" : "Find on YouTube"}</DialogTitle>
          <DialogDescription>
            {own
              ? `Tracks imported from ${OWN_SOURCE_NAMES[item.source_type] ?? sourceLabel(item.source_type)} come with their own file, so nothing is searched: each track’s source is listed, ready to download.`
              : "Sonara searches YouTube Music (then regular YouTube) for tracks that aren’t in your library and scores each result like a library match."}
          </DialogDescription>
        </DialogHeader>
        <RadioGroup value={scope} onValueChange={setScope} className="grid gap-2" aria-label="Which tracks">
          {[
            ["all", `All tracks not in your library (${missing.toLocaleString()})`, false],
            ["selected", `Selected tracks (${selectedIds.length})`, selectedIds.length === 0],
          ].map(([value, title, disabled]) => (
            <Label
              key={String(value)}
              htmlFor={`find-${value}`}
              className="flex cursor-pointer items-center gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5 has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-60"
            >
              <RadioGroupItem id={`find-${value}`} value={String(value)} disabled={Boolean(disabled)} />
              <span className="text-sm">{title}</span>
            </Label>
          ))}
        </RadioGroup>
        {canAcquire ? (
          <div className="grid gap-2 rounded-xl border p-3">
            <div className="flex items-start gap-2">
              <Checkbox id="find-download" checked={download} onCheckedChange={(v) => setDownload(v === true)} />
              <Label htmlFor="find-download" className="text-sm font-medium">
                {own ? "Download them automatically" : "Download confident matches automatically"}
              </Label>
            </div>
            <p className="text-xs text-muted-foreground">
              {own
                ? "Downloads only come from authorized sources"
                : `Only matches scoring ${thresholds.auto} or more download on their own; live, remix and sped-up versions are never picked; and downloads only come from authorized sources`}
              {canManage ? (
                <>
                  {" "}
                  (
                  <Link href="/settings/acquisition" className="font-medium text-foreground underline-offset-4 hover:underline" onClick={() => onOpenChange(false)}>
                    Settings → Acquisition
                  </Link>
                  )
                </>
              ) : null}
              {own ? "." : ". You can download any other candidate yourself afterwards."}
            </p>
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">{own ? "You’ll see each track’s source." : "You’ll see the best YouTube candidates for each track."} Your role doesn’t include downloading.</p>
        )}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={() => find.mutate()} disabled={find.isPending || (scope === "all" ? missing === 0 : selectedIds.length === 0)}>
            {find.isPending ? "Starting…" : own ? "Find sources" : "Search YouTube"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
