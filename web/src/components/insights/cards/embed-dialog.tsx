"use client";

/**
 * Sonara Insights (Phase 43, 58.40), W5: a card on another website: what it shows there, until when, which sites may frame it,
 * and the lines to copy. Its address opens this card and nothing else. Unlike a link's, the lines can be read again later.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { embedsApi, linksApi } from "@/lib/insights/w5/api";
import { busyDelay, retryBusy } from "@/lib/insights/w5/busy";
import { sharingKeys } from "@/lib/insights/w5/keys";
import type { CardAsk, CardDesign, Embed, EmbedCode, EmbedOptions } from "@/lib/insights/w5/types";
import { embedName, withOrigin } from "@/lib/insights/w5/words";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { CardPictureView, useObjectUrl } from "../sharing/card-picture";
import { DelayField, FOREVER, type Until, untilInstant, UntilField } from "../sharing/fields";
import { useFocusReturn } from "@/components/ui/use-focus-return";
import { InNoNumber, Problems } from "../sharing/notes";
import { useLinkPicture } from "../sharing/use-pictures";

const LINES: { value: keyof EmbedCode; label: string; detail: string }[] = [
  { value: "script", label: "One line of script", detail: "Puts a frame with the card where the line stands." },
  { value: "iframe", label: "A frame", detail: "For pages that don’t allow scripts. Names can be selected and read aloud." },
  { value: "image", label: "A picture (HTML)", detail: "Works almost everywhere, also where frames aren’t allowed." },
  { value: "markdown", label: "A picture (Markdown)", detail: "For a README or a forum." },
  { value: "png", label: "The picture’s address", detail: "PNG." },
  { value: "svg", label: "The picture’s address (SVG)", detail: "Sharp in every size." },
  { value: "json", label: "The numbers (JSON)", detail: "For a site that draws the card itself." },
];

export function EmbedLines({ embed }: { embed: Embed }) {
  const [line, setLine] = useState<keyof EmbedCode>("script");
  if (!embed.code) return <p className="text-sm text-muted-foreground">There are no lines to copy any more.</p>;
  const text = withOrigin(embed.code[line], window.location.origin);
  const chosen = LINES.find((l) => l.value === line)!;
  const framed = line === "script" || line === "iframe" || line === "json";
  return (
    <div className="grid gap-4">
      <FormField label="How" hint={chosen.detail}>
        {(c) => <SelectField {...c} value={line} onValueChange={setLine} options={LINES} />}
      </FormField>
      <FormField label="Copy this to your page">{(c) => <Textarea {...c} readOnly rows={4} value={text} onFocus={(e) => e.currentTarget.select()} className="font-mono text-xs break-all" data-testid="embed-code" />}</FormField>
      {!framed && embed.allowed_domains.length > 0 && <p className="text-sm text-pretty text-muted-foreground">A picture can’t be limited to a site: whoever has its address can show it anywhere.</p>}
      <div>
        <CopyButton value={text} label="Copy" />
      </div>
    </div>
  );
}

export interface EmbedForm {
  name: string;
  delay: number;
  showName: boolean;
  domains: string;
  until: Until;
}

/** "music.example, https://blog.example/" as the list of hosts the server takes. */
export function readDomains(text: string): string[] {
  return [...new Set(text.split(/[\s,;]+/).map((d) => d.replace(/^[a-z]+:\/\//i, "").replace(/\/.*$/, "").toLowerCase()).filter(Boolean))];
}

const fieldError = (error: unknown, field: string): string | null => {
  const fields = isApiError(error) ? (error.details?.fields as Record<string, string[]> | undefined) : undefined;
  const found = fields && Object.entries(fields).find(([key]) => key === field || key.startsWith(`${field}[`) || key.startsWith(`${field}.`));
  return found?.[1][0] ?? null;
};

/** Making one (`card` and `design`), or changing `embed`. */
export function EmbedDialog({ card, design, name, embed, onClose }: { card: CardAsk; design: CardDesign; name: string; embed?: Embed; onClose: () => void }) {
  const queryClient = useQueryClient();
  const focus = useFocusReturn();
  const [form, setForm] = useState<EmbedForm>(() => ({
    name: embed?.name ?? "",
    delay: embed?.options?.delay_days ?? 1,
    showName: embed?.options?.show_name ?? false,
    domains: embed?.allowed_domains.join("\n") ?? "",
    until: { choice: embed?.expires_at ? "day" : FOREVER, day: embed?.expires_at?.slice(0, 10) ?? "" },
  }));
  const set = (changes: Partial<EmbedForm>) => setForm((f) => ({ ...f, ...changes }));
  const options: EmbedOptions = { card: { ...card, hide: true }, design, delay_days: form.delay, show_name: form.showName };
  const settled = useDebouncedValue(options, 400);
  const preview = useQuery({ queryKey: sharingKeys.embedPreview(settled), queryFn: () => embedsApi.preview(settled), retry: retryBusy, retryDelay: busyDelay, placeholderData: keepPreviousData, staleTime: 30_000 });
  // The picture of a live link with the same delay and name is the picture of this embed.
  const picture = useLinkPicture({ kind: "card", mode: "live", card: settled.card, design: settled.design, delay_days: settled.delay_days, show_name: settled.show_name, include_imported: settled.card.include_imported === true }, Boolean(preview.data?.card.content));
  const src = useObjectUrl(picture.data?.blob);
  const ends = untilInstant(form.until, 3650);
  const links = useQuery({ queryKey: sharingKeys.links, queryFn: () => linksApi.list() });
  const save = useMutation({
    mutationFn: () => {
      const body = { name: form.name.trim(), options, allowed_domains: readDomains(form.domains), expires_at: ends ?? null };
      return embed ? embedsApi.update(embed.id, body) : embedsApi.create(body);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: sharingKeys.embeds });
      if (embed) {
        toast.success("Saved. Pages that show it change with it.");
        onClose();
      }
    },
    onError: () => {},
  });
  const problems = preview.data?.problems ?? [];
  const made = !embed && save.data;
  const known = ["allowed_domains", "expires_at", "name"].map((f) => fieldError(save.error, f));
  return (
    <Dialog open onOpenChange={(open) => !open && !save.isPending && onClose()}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl" data-testid="embed-dialog" {...focus}>
        <DialogHeader>
          <DialogTitle className="break-words" dir="auto">
            {embed ? `Change “${embedName(embed)}”` : `Put “${name}” on a website`}
          </DialogTitle>
          <DialogDescription>Everybody who opens that website sees this card, kept up to date. It shows nothing else, and you can take it away at any time.</DialogDescription>
        </DialogHeader>
        {made ? (
          <>
            <p role="status" className="text-sm font-medium">
              It works now. You’ll find these lines again under “What you share”.
            </p>
            <EmbedLines embed={made} />
            <DialogFooter>
              <Button onClick={onClose}>Done</Button>
            </DialogFooter>
          </>
        ) : links.data?.available === false ? (
          <div className="grid gap-1 text-sm" data-testid="embed-unavailable">
            <p className="font-medium">This can’t be done now</p>
            <p className="text-pretty text-muted-foreground">{links.data.reason}</p>
          </div>
        ) : (
          <>
            <div className="grid gap-4 sm:grid-cols-2">
              <DelayField value={form.delay} onChange={(delay) => set({ delay })} hint="So nobody can follow what you’re playing now." />
              <UntilField value={form.until} onChange={(until) => set({ until })} forever maxDays={3650} />
              <FormField label="Name for your list" optional error={known[2]}>
                {(c) => <Input {...c} value={form.name} maxLength={100} onChange={(e) => set({ name: e.target.value })} autoComplete="off" />}
              </FormField>
              <FormField label="Only on these sites" optional hint="One per line, like music.example. Counts for the frame and the numbers; a picture can’t be limited." error={known[0]}>
                {(c) => <Textarea {...c} rows={2} value={form.domains} onChange={(e) => set({ domains: e.target.value })} spellCheck={false} />}
              </FormField>
            </div>
            <div className="border-y">
              <SwitchRow title="Show my name" description="Your display name on the card, never the name you sign in with." control={(c) => <Switch {...c} checked={form.showName} onCheckedChange={(showName) => set({ showName })} />} />
            </div>
            <section className="grid gap-2" aria-labelledby="embed-preview">
              <h3 id="embed-preview" className="text-sm font-semibold">
                What the website shows
              </h3>
              {preview.isPending ? (
                <div role="status" aria-label="Making the preview">
                  <Skeleton className="h-60 rounded-xl" aria-hidden />
                </div>
              ) : preview.isError ? (
                <ErrorState error={preview.error} title="Couldn’t make the preview" onRetry={() => void preview.refetch()} />
              ) : preview.data.card.content ? (
                <CardPictureView src={src} content={preview.data.card.content} pictures={preview.data.card.pictures} design={preview.data.card.design} busy={preview.isFetching || picture.isFetching} problem={picture.isError ? errorMessage(picture.error, "Couldn’t draw it.") : undefined} />
              ) : (
                <p className="text-sm text-muted-foreground">{preview.data.card.message}</p>
              )}
            </section>
            <Problems problems={problems} />
            {preview.data && <InNoNumber hidden={preview.data.hidden} />}
            {save.isError && !known.some(Boolean) && <ErrorState error={save.error} title="Couldn’t save it" />}
            <DialogFooter>
              <Button variant="outline" onClick={onClose} disabled={save.isPending}>
                Cancel
              </Button>
              <Button onClick={() => save.mutate()} disabled={save.isPending || !preview.data || problems.length > 0 || ends === undefined} data-testid="embed-save">
                {save.isPending ? "Saving…" : embed ? "Save" : "Make it"}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
