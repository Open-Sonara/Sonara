"use client";

/**
 * Sonara Time Machine (Phase 41), W3: fields that memories and life chapters share: an approximate date (a year, a
 * month or a day, typed as 2015, 2015-09 or 2015-09-01 and read back in words), tags, and the person's own image
 * (uploaded to Time Machine, served only to them; never library artwork). Demo guests can't upload.
 */
import { useMutation } from "@tanstack/react-query";
import { ImagePlus, Trash2 } from "lucide-react";
import { useId, useRef } from "react";
import { toast } from "sonner";
import { DemoReason } from "@/components/demo/demo-reason";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/errors";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { approxLabel, parseApprox } from "@/lib/timemachine/approx";
import { cleanTags } from "@/lib/timemachine/chapters";
import { IMAGE_ACCEPT, imageFileError, imageSrc, imagesApi, type TimeMachineImage } from "@/lib/timemachine/images";
import { cn } from "@/lib/utils";

export function ApproxDateField({
  label,
  value,
  onChange,
  error,
  optional,
  className,
  testId,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  error?: string | null;
  optional?: boolean;
  className?: string;
  testId?: string;
}) {
  const reads = parseApprox(value) ? approxLabel(value) : null;
  return (
    <FormField
      label={label}
      optional={optional}
      error={error}
      className={cn("w-full min-[420px]:w-52", className)}
      hint={reads ? `Reads “${reads}”.` : "A year (2015), a month (2015-09) or a day (2015-09-01)."}
    >
      {(control) => <Input {...control} value={value} inputMode="numeric" autoComplete="off" maxLength={10} placeholder="2015-09" onChange={(e) => onChange(e.target.value.replace(/[^\d-]/g, ""))} data-testid={testId} />}
    </FormField>
  );
}

export function TagsField({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const tags = cleanTags(value);
  return (
    <FormField
      label="Tags"
      optional
      hint={
        tags.length ? (
          <span className="flex flex-wrap items-center gap-1">
            Saved as:
            {tags.map((t) => (
              <span key={t} className="rounded-full border px-2 py-px text-xs">
                {t}
              </span>
            ))}
          </span>
        ) : (
          "Separate tags with commas."
        )
      }
    >
      {(control) => <Input {...control} value={value} onChange={(e) => onChange(e.target.value)} autoComplete="off" placeholder="summer, road trip" />}
    </FormField>
  );
}

/** The person's own image for a memory or chapter: upload, see it, remove it. */
export function ImageField({ image, onChange, alt }: { image: TimeMachineImage | null; onChange: (image: TimeMachineImage | null) => void; alt: string }) {
  const inputId = useId();
  const hintId = useId();
  const input = useRef<HTMLInputElement>(null);
  const demo = useDemoRestriction("uploads");
  const upload = useMutation({
    mutationFn: (file: File) => imagesApi.upload(file),
    onSuccess: (uploaded) => onChange(uploaded),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t upload the image.")),
  });
  return (
    <div className="grid gap-2">
      <span className="text-sm font-medium">
        Image <span className="font-normal text-muted-foreground">(optional)</span>
      </span>
      {image ? (
        <div className="flex flex-wrap items-end gap-3">
          {/* eslint-disable-next-line @next/next/no-img-element -- the person's own image, served by Sonara only to them */}
          <img src={imageSrc(image)} alt={alt} className="max-h-40 max-w-full rounded-xl border object-contain" data-testid="timemachine-image-preview" />
          <Button type="button" variant="outline" size="sm" onClick={() => onChange(null)}>
            <Trash2 aria-hidden /> Remove image
          </Button>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={input}
            id={inputId}
            type="file"
            accept={IMAGE_ACCEPT}
            className="hidden"
            tabIndex={-1}
            aria-hidden
            disabled={Boolean(demo) || upload.isPending}
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (!file) return;
              const problem = imageFileError(file);
              if (problem) toast.error(problem);
              else upload.mutate(file);
            }}
            data-testid="timemachine-image-input"
          />
          <Button type="button" variant="outline" size="sm" disabled={Boolean(demo) || upload.isPending} onClick={() => input.current?.click()} aria-describedby={hintId}>
            <ImagePlus aria-hidden /> {upload.isPending ? "Uploading…" : "Add an image"}
          </Button>
          {demo && <DemoReason />}
        </div>
      )}
      <p id={hintId} className="text-[0.8rem] text-muted-foreground">
        JPEG, PNG, WebP or GIF up to 20 MB. Only you can see it; it’s stored without its location and camera details.
      </p>
    </div>
  );
}
