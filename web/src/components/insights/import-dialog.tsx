"use client";

/**
 * Sonara Insights (Phase 43, 58.35): a dashboard or a report from a file somebody saved, also on another server. Before
 * anything is made it says what will be in it, and what this server couldn't match.
 */
import { useMutation } from "@tanstack/react-query";
import { FileUp } from "lucide-react";
import { useId, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { NAME_MAX } from "@/lib/insights/w4/dashboard";
import type { PortableReview } from "@/lib/insights/w4/types";

/** More than any dashboard or report of Sonara's takes. */
const MOST_BYTES = 2 * 1024 * 1024;

const WHY: Record<PortableReview["unmatched"][number]["reason"], string> = {
  missing: "isn’t in this library",
  several: "could be several things in this library",
  private: "only existed on the server it comes from",
};

class NotAFile extends Error {}

/** The server's word about the file itself ("was made by a newer version of Sonara") as a sentence. */
function refusal(error: unknown): string {
  if (error instanceof NotAFile) return error.message;
  const about = isApiError(error) ? error.fields.file?.[0] : undefined;
  return about ? `This file ${about.replace(/\.$/, "")}.` : errorMessage(error, "Couldn’t import this.");
}

async function read(file: File): Promise<Record<string, unknown>> {
  if (file.size > MOST_BYTES) throw new NotAFile("This file is too large to be a dashboard or a report.");
  try {
    const found: unknown = JSON.parse(await file.text());
    if (found && typeof found === "object" && !Array.isArray(found)) return found as Record<string, unknown>;
  } catch {
    // Said below.
  }
  throw new NotAFile("This isn’t a file saved by Sonara Insights.");
}

export interface ImportAsk {
  file: Record<string, unknown>;
  name?: string;
  preview?: boolean;
}

export function ImportDialog({ what, send, onMade, onClose }: { what: "dashboard" | "report"; send: (ask: ImportAsk) => Promise<PortableReview>; onMade: () => void; onClose: () => void }) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [name, setName] = useState("");
  const look = useMutation({
    mutationFn: async (file: File) => {
      const contents = await read(file);
      return { contents, review: await send({ file: contents, preview: true }) };
    },
    onSuccess: ({ review }) => setName(review.name),
  });
  const make = useMutation({ mutationFn: () => send({ file: look.data!.contents, name: name.trim() || undefined }), onSuccess: onMade });
  const review = look.data?.review;
  const error = make.error ?? look.error;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-lg" data-testid="insights-import">
        <DialogHeader>
          <DialogTitle>{review ? `Import “${review.name}”` : `Import a ${what}`}</DialogTitle>
          <DialogDescription>{review ? "What will be made here." : `A file somebody saved from a ${what}, also on another server. It holds what is shown, never the numbers.`}</DialogDescription>
        </DialogHeader>
        <form
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            e.stopPropagation();
            make.mutate();
          }}
        >
          {/* The button opens it: the browser's own control has its own words and looks. */}
          <input
            ref={input}
            id={id}
            type="file"
            accept=".json,application/json"
            className="sr-only"
            aria-label="File to import"
            tabIndex={-1}
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (file) {
                make.reset();
                look.mutate(file);
              }
            }}
            data-testid="insights-import-file"
          />
          {!review ? (
            <Button type="button" variant="outline" className="justify-self-start" onClick={() => input.current?.click()} disabled={look.isPending}>
              <FileUp aria-hidden /> {look.isPending ? "Reading it…" : "Choose a file"}
            </Button>
          ) : (
            <>
              <FormField label="Name">{(c) => <Input {...c} value={name} maxLength={NAME_MAX} dir="auto" onChange={(e) => setName(e.target.value)} />}</FormField>
              <p className="text-sm">{review.widgets === 1 ? "1 widget" : `${review.widgets} widgets`}</p>
              {review.unmatched.length > 0 && (
                <div className="grid gap-1.5 text-sm" data-testid="import-unmatched">
                  <p className="font-medium">Not matched here</p>
                  <p className="text-pretty text-muted-foreground">These parts of filters match nothing until you choose something for them, so no widget shows more than it says.</p>
                  <ul className="grid list-disc gap-1 pl-5">
                    {review.unmatched.map((u, i) => (
                      <li key={i} className="break-words">
                        <span dir="auto">{u.name ? `“${u.name}”` : `A ${u.kind ?? u.field ?? "thing"}`}</span> {WHY[u.reason]}
                        {u.title && <span className="text-muted-foreground"> (in {u.title})</span>}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {review.problems.length > 0 && (
                <div className="grid gap-1.5 text-sm" data-testid="import-problems">
                  <p className="font-medium">Won’t show anything for now</p>
                  <ul className="grid list-disc gap-1 pl-5">
                    {review.problems.map((p) => (
                      <li key={p.widget} className="break-words">
                        {p.title}: {p.reason}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {what === "report" && <p className="text-sm text-pretty text-muted-foreground">It doesn’t run by itself until you turn its schedule on.</p>}
            </>
          )}
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {refusal(error)}
            </p>
          )}
          <DialogFooter>
            {review && (
              <Button type="button" variant="ghost" className="sm:mr-auto" onClick={() => input.current?.click()} disabled={make.isPending}>
                Another file
              </Button>
            )}
            <Button type="button" variant="outline" onClick={onClose} disabled={make.isPending}>
              Cancel
            </Button>
            {review && (
              <Button type="submit" disabled={make.isPending} data-testid="insights-import-make">
                {make.isPending ? "Importing…" : "Import"}
              </Button>
            )}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
