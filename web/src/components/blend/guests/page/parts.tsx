"use client";

/** Sonara Blend (Phase 42), guests (BQ): what the parts of the guest page share. */
import { useEffect, useRef, type ReactNode } from "react";
import { SonaraLogo } from "@/components/layout/logo";
import { Artwork, Mosaic } from "@/components/player/artwork";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import type { GuestArtist } from "@/lib/blend/guest-client";
import { cn } from "@/lib/utils";

/** The page around every state. */
export function GuestFrame({ children }: { children: ReactNode }) {
  return (
    <main className="mx-auto grid w-full max-w-2xl gap-6 px-4 py-6 sm:px-6 sm:py-10" data-testid="blend-guest">
      <SonaraLogo markClassName="size-6" />
      {children}
    </main>
  );
}

/**
 * The heading of a state. `focus`: the state replaced another one, so keyboards and screen readers start here instead of at
 * a control that is gone.
 */
export function GuestTitle({ children, focus, className }: { children: ReactNode; focus?: boolean; className?: string }) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (focus) ref.current?.focus();
  }, [focus]);
  return (
    <h1 ref={ref} tabIndex={-1} className={cn("text-xl font-semibold tracking-tight break-words outline-none sm:text-2xl", className)}>
      {children}
    </h1>
  );
}

export function GuestCover({ cover, className }: { cover: string[]; className?: string }) {
  if (cover.length === 0) return null;
  return cover.length === 1 ? <Artwork src={cover[0]} size={256} className={className} sizes="96px" /> : <Mosaic urls={cover} className={className} />;
}

export function Section({ title, description, children }: { title: string; description?: ReactNode; children: ReactNode }) {
  return (
    <section className="grid gap-3" aria-label={title}>
      <div className="grid gap-1">
        <h2 className="text-base font-semibold">{title}</h2>
        {description && <div className="text-sm text-muted-foreground text-pretty">{description}</div>}
      </div>
      {children}
    </section>
  );
}

/** A choice that is on or off, for longer lists of them. */
export function Chip({ pressed, disabled, onClick, children }: { pressed: boolean; disabled?: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      disabled={disabled && !pressed}
      onClick={onClick}
      className={cn(
        "inline-flex h-8 items-center rounded-full border px-3 text-sm outline-none transition-colors focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
        pressed ? "border-primary bg-primary text-primary-foreground" : "bg-background hover:bg-muted",
      )}
    >
      {children}
    </button>
  );
}

export function ChipGroup({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <div role="group" aria-label={label} className="grid gap-2">
      <p className="text-sm font-medium" aria-hidden>
        {label}
      </p>
      {hint && <p className="text-[0.8rem] text-muted-foreground">{hint}</p>}
      <div className="flex flex-wrap gap-2">{children}</div>
    </div>
  );
}

/** One question with a few answers; null is "no preference". */
export function Question<T extends string>({
  label,
  value,
  answers,
  onChange,
}: {
  label: string;
  value: T | null;
  answers: readonly { value: T; label: string }[];
  onChange: (value: T | null) => void;
}) {
  const all = [...answers, { value: "", label: "No preference" }];
  return (
    <div className="grid gap-2">
      <p className="text-sm font-medium" aria-hidden>
        {label}
      </p>
      <RadioGroup aria-label={label} value={value ?? ""} onValueChange={(v) => onChange((v || null) as T | null)} className="flex flex-wrap gap-x-5 gap-y-2">
        {all.map((answer) => (
          <Label key={answer.value} className="flex min-h-6 items-center gap-2 text-sm font-normal">
            <RadioGroupItem value={answer.value} aria-label={answer.label} />
            {answer.label}
          </Label>
        ))}
      </RadioGroup>
    </div>
  );
}

export const artistNames = (artists: GuestArtist[]): string => artists.map((a) => a.name).join(", ");
