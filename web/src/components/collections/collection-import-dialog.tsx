"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileUp, Link2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useId, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { collectionKeys } from "@/lib/collections/api";
import { experienceApi, experienceKeys, importBodyFor, type ImportBody, type ImportReview } from "@/lib/collections/experience";

const MAX_BYTES = 10 * 1024 * 1024;

/** What happened to an import, in words (the collection waits paused for review). */
export function reviewSummary(review: ImportReview): string[] {
  const lines: string[] = [];
  const r = review.requirements;
  if (r.job_id) lines.push(`${r.in_file.toLocaleString("en-US")} recordings are being added in the background.`);
  else if (r.pending) lines.push(r.pending);
  else lines.push(`${r.added.toLocaleString("en-US")} of ${r.in_file.toLocaleString("en-US")} recordings added.`);
  if (r.skipped) lines.push(`${r.skipped} had neither a title nor an identifier and were left out.`);
  if (r.exclusions_in_file) lines.push(`${r.exclusions_applied ?? 0} of ${r.exclusions_in_file} exclusions applied.`);
  if (review.automation.monitoring_in_file && review.automation.monitoring_in_file !== "disabled") lines.push("Monitoring from the file is off until you turn it on.");
  if (review.automation.acquisition_mode_in_file && review.automation.acquisition_mode_in_file !== "disabled") lines.push("Acquisition from the file is off until you turn it on.");
  return [...lines, ...review.notes];
}

/**
 * Import a collection: a Sonara collection file, a playlist file (CSV, M3U, plain text, Spotify or Sonara playlist
 * export) or a link to a service's playlist or album. It arrives paused with monitoring and acquisition off.
 */
export function CollectionImportDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const canLink = hasPermission(user, "imports.create");
  const fileId = useId();
  const nameId = useId();
  const urlId = useId();
  const [tab, setTab] = useState<"file" | "link">("file");
  const [file, setFile] = useState<{ name: string; text: string } | null>(null);
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const run = useMutation({
    mutationFn: (body: ImportBody) => experienceApi.import(body),
    onSuccess: ({ collection, review }) => {
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      void queryClient.invalidateQueries({ queryKey: experienceKeys.overview });
      toast.success(`Imported “${collection.name}”`, { description: reviewSummary(review).join(" ") });
      onOpenChange(false);
      router.push(`/collections/${collection.id}`);
    },
    onError: (e) => setProblem(errorMessage(e, "Couldn’t import that.")),
  });

  const pick = async (picked: File | undefined) => {
    setProblem(null);
    if (!picked) return setFile(null);
    if (picked.size > MAX_BYTES) return setProblem("Files can be at most 10 MB.");
    setFile({ name: picked.name, text: await picked.text() });
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setProblem(null);
    const title = name.trim() || undefined;
    if (tab === "file") {
      if (!file) return setProblem("Choose a file.");
      run.mutate(importBodyFor(file.text, file.name, title));
    } else {
      if (!/^https?:\/\//i.test(url.trim())) return setProblem("Paste a link that starts with https://.");
      run.mutate(title ? { url: url.trim(), name: title } : { url: url.trim() });
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !run.isPending && onOpenChange(o)}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="collection-import">
        <form onSubmit={submit} className="grid gap-4" noValidate>
          <DialogHeader>
            <DialogTitle>Import a collection</DialogTitle>
            <DialogDescription>
              It arrives paused, with monitoring and acquisition off, so you can review it first. Provider ids are kept; nothing is downloaded.
            </DialogDescription>
          </DialogHeader>
          <Tabs value={tab} onValueChange={(v) => setTab(v as "file" | "link")}>
            <TabsList>
              <TabsTrigger value="file">
                <FileUp aria-hidden /> From a file
              </TabsTrigger>
              {canLink && (
                <TabsTrigger value="link">
                  <Link2 aria-hidden /> From a link
                </TabsTrigger>
              )}
            </TabsList>
            <TabsContent value="file" className="grid gap-2 pt-2">
              <Label htmlFor={fileId}>File</Label>
              <Input
                id={fileId}
                type="file"
                accept=".json,.csv,.tsv,.m3u,.m3u8,.txt,application/json,text/csv,text/plain"
                onChange={(e) => void pick(e.target.files?.[0])}
                data-testid="collection-import-file"
              />
              <p className="text-xs text-muted-foreground">A Sonara collection file, CSV, M3U, a text list (“Artist - Title” per line) or a Spotify or Sonara playlist export.</p>
            </TabsContent>
            {canLink && (
              <TabsContent value="link" className="grid gap-2 pt-2">
                <Label htmlFor={urlId}>Link to a playlist or album</Label>
                <Input id={urlId} type="url" inputMode="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://" autoComplete="off" />
              </TabsContent>
            )}
          </Tabs>
          <div className="grid gap-2">
            <Label htmlFor={nameId}>Name (optional)</Label>
            <Input id={nameId} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} placeholder="The file’s or playlist’s name" />
          </div>
          {problem && (
            <p role="alert" className="text-sm text-destructive">
              {problem}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={run.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={run.isPending}>
              {run.isPending ? "Importing…" : "Import"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
