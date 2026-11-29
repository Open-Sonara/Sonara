"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Flag, Share2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Textarea } from "@/components/ui/textarea";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Lyrics, LyricsContribution } from "@/lib/api/types";

/** What the newest contribution says, in a sentence. */
export function contributionStatus(c: LyricsContribution): string {
  const what = c.kind === "publish" ? (c.word_synced ? "Word-synced lyrics" : "Lyrics") : "Your report";
  switch (c.status) {
    case "queued":
    case "working":
      return c.kind === "publish" ? "Sharing with LRCLIB…" : "Sending the report to LRCLIB…";
    case "sent":
      return c.kind === "publish" ? `${what} shared with LRCLIB.` : "Report sent to LRCLIB.";
    default:
      return `${c.kind === "publish" ? "Sharing" : "Reporting"} failed${c.message ? `: ${c.message}` : "."}`;
  }
}

/**
 * Share a track's lyrics with LRCLIB (public and permanent, so it's confirmed first) or report the LRCLIB lyrics it
 * got as wrong. Shown to people allowed to share when an administrator turned sharing on.
 */
export function LyricsSharing({ trackId, lyrics }: { trackId: string; lyrics: Lyrics }) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const [reporting, setReporting] = useState(false);
  const [reason, setReason] = useState("");
  const allowed = lyrics.share === "available" || lyrics.share === "unavailable";
  const contributions = useQuery({
    queryKey: queryKeys.lyricsContributions(trackId),
    queryFn: () => tracksApi.lyricsContributions(trackId),
    enabled: allowed,
    refetchInterval: (q) => (q.state.data?.items.some((c) => c.status === "queued" || c.status === "working") ? 3000 : false),
  });
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.lyricsContributions(trackId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.lyrics(trackId), exact: true });
  };
  const report = useMutation({
    mutationFn: () => tracksApi.reportLyrics(trackId, reason.trim() || null),
    onSuccess: () => {
      toast.success("Sending the report to LRCLIB");
      setReporting(false);
      setReason("");
      refresh();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t report the lyrics.")),
  });
  if (!allowed) return null;
  const latest = contributions.data?.items[0];

  return (
    <div className="grid gap-1.5" data-testid="lyrics-sharing">
      <div className="flex flex-wrap items-center gap-1.5">
        {lyrics.share === "available" && (
          <Button size="sm" variant="ghost" onClick={() => setConfirming(true)}>
            <Share2 aria-hidden /> Share to LRCLIB
          </Button>
        )}
        {lyrics.can_report && (
          <Button size="sm" variant="ghost" onClick={() => setReporting(true)}>
            <Flag aria-hidden /> Report to LRCLIB
          </Button>
        )}
      </div>
      {latest && (
        <p className="text-xs text-muted-foreground" aria-live="polite" data-testid="lyrics-sharing-status">
          {contributionStatus(latest)}
        </p>
      )}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Share these lyrics with LRCLIB?"
        description={
          <>
            LRCLIB is a free, public lyrics database that many music players read. Sonara sends the song’s title, artist, album and length with
            the lyrics{lyrics.word_synced ? " and their word timings" : ""}, never who shared them.{" "}
            <strong>Shared lyrics can’t be taken back:</strong> LRCLIB keeps every version. Only share lyrics you checked against the song.
          </>
        }
        confirmLabel="Share"
        onConfirm={async () => {
          try {
            await tracksApi.shareLyrics(trackId);
            toast.success("Sharing with LRCLIB (this takes a few seconds)");
            refresh();
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t share the lyrics."));
            throw error;
          }
        }}
      />
      <Dialog open={reporting} onOpenChange={setReporting}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Report these lyrics to LRCLIB</DialogTitle>
            <DialogDescription>Tell LRCLIB its lyrics for this song are wrong. The report goes to LRCLIB, not to anyone here.</DialogDescription>
          </DialogHeader>
          <FormField label="What’s wrong" optional hint="For example: lyrics of another song, wrong timings, wrong artist.">
            {(control) => <Textarea {...control} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} className="min-h-24" />}
          </FormField>
          <DialogFooter>
            <Button variant="outline" onClick={() => setReporting(false)}>
              Cancel
            </Button>
            <Button onClick={() => report.mutate()} disabled={report.isPending}>
              {report.isPending ? "Sending…" : "Report"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
