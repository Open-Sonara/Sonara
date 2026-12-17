/**
 * Sonara Blend (Phase 42): a person in a Blend as the API names them to the person asking. `<Person>` is a small disc and
 * the name: initials in the person's color for someone named, a person mark in their color for "You", and a plain dashed
 * disc without any color for someone without a name ("Participant", "A participant", "A former participant"). The name
 * is always there as text (visible, or for screen readers with `hideName`), so a color never says anything alone. Nothing
 * about a nameless person is rendered that could link two of their entries: no id, no color, no initials.
 * `<People>` is a row of them with "and 3 others".
 */
import { UserRound } from "lucide-react";
import { initials } from "@/lib/playlists/sharing";
import { cn } from "@/lib/utils";

/** What the API sends about someone: `BlendPerson`, `BlendParticipant`, `BlendFace`, a member, a share or a "Who". */
export interface PersonLike {
  member_id?: string | null;
  name?: string | null;
  /** 0–11; null for people without a name. */
  color?: number | null;
  you?: boolean;
  /** Members list: they take part without their name. */
  anonymous?: boolean;
}

export const NAMELESS = "Participant";

/** Theme chart tokens for the twelve colors (5 tokens, so colors repeat; the name always tells people apart). */
const COLORS = [
  "bg-chart-1/20 ring-chart-1",
  "bg-chart-2/20 ring-chart-2",
  "bg-chart-3/20 ring-chart-3",
  "bg-chart-4/20 ring-chart-4",
  "bg-chart-5/20 ring-chart-5",
] as const;

/** Whether nothing may be shown that tells this person apart: no name for the person asking. */
export function isNameless(person: PersonLike): boolean {
  if (person.you) return false;
  // `null` (not a missing field) is how the API says it: a missing id or color means the shape has none
  return !person.name?.trim() || person.member_id === null || person.color === null || person.anonymous === true;
}

/** The words for someone: "You", their name, or the API's word for someone without one (default "Participant"). */
export function personLabel(person: PersonLike): string {
  if (person.you) return "You";
  return person.name?.trim() || NAMELESS;
}

/** The disc's classes for a color (null: no color). */
export function personColorClass(color: number | null | undefined): string | null {
  if (color === null || color === undefined || !Number.isInteger(color) || color < 0) return null;
  return COLORS[color % COLORS.length];
}

const SIZES = {
  sm: "size-6 text-[0.625rem]",
  md: "size-8 text-xs",
  lg: "size-10 text-sm",
} as const;

export interface PersonProps {
  person: PersonLike;
  size?: keyof typeof SIZES;
  /** Only the disc; the name stays for screen readers and as the disc's tooltip. */
  hideName?: boolean;
  /** Words after the name ("(guest)", "· owner"). */
  suffix?: string;
  className?: string;
}

/** The disc alone (decorative: the name next to it, or in `label`, is what's read). */
export function PersonDisc({ person, size = "sm", className }: { person: PersonLike; size?: keyof typeof SIZES; className?: string }) {
  const nameless = isNameless(person);
  const color = nameless ? null : personColorClass(person.color);
  return (
    <span
      aria-hidden
      data-testid="blend-person-disc"
      data-nameless={nameless || undefined}
      className={cn(
        "grid shrink-0 place-items-center rounded-full font-semibold leading-none",
        SIZES[size],
        nameless ? "border border-dashed border-muted-foreground/60 text-muted-foreground" : cn("text-foreground ring-2 ring-inset", color ?? "bg-muted ring-border"),
        className,
      )}
    >
      {nameless || person.you ? <UserRound className="size-[60%]" strokeWidth={2} /> : initials(personLabel(person))}
    </span>
  );
}

export function Person({ person, size = "sm", hideName = false, suffix, className }: PersonProps) {
  const label = personLabel(person);
  const text = suffix ? `${label} ${suffix}` : label;
  return (
    <span className={cn("inline-flex min-w-0 max-w-full items-center gap-1.5", className)} data-testid="blend-person" title={hideName ? text : undefined}>
      <PersonDisc person={person} size={size} />
      <span className={cn(hideName ? "sr-only" : "min-w-0 text-sm break-words")}>{text}</span>
    </span>
  );
}

export interface PeopleProps {
  people: readonly PersonLike[];
  /** How many more there are beyond `people` (null or 0: nothing is said). */
  others?: number | null;
  /** Show at most this many; the rest join "and N others" (default 5). */
  max?: number;
  /** The list's accessible name ("Who likes this"). */
  label?: string;
  size?: PersonProps["size"];
  hideNames?: boolean;
  className?: string;
}

/** "and 1 other", "and 3 others". */
export function othersText(n: number): string {
  return n === 1 ? "and 1 other" : `and ${n.toLocaleString("en-US")} others`;
}

export function People({ people, others = 0, max = 5, label, size = "sm", hideNames = false, className }: PeopleProps) {
  const limit = Math.max(1, max);
  const shown = people.slice(0, limit);
  const more = people.length - shown.length + (others ?? 0);
  if (shown.length === 0 && more <= 0) return null;
  return (
    <div className={cn("flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1", className)} data-testid="blend-people">
      {shown.length > 0 && (
        <ul aria-label={label} className={cn("flex min-w-0 flex-wrap items-center", hideNames ? "gap-1" : "gap-x-3 gap-y-1")}>
          {shown.map((person, i) => (
            // the position, never an id: nothing in the page may tie two nameless entries together
            <li key={i} className="min-w-0">
              <Person person={person} size={size} hideName={hideNames} />
            </li>
          ))}
        </ul>
      )}
      {more > 0 && <span className="text-sm text-muted-foreground">{shown.length > 0 ? othersText(more) : `${more.toLocaleString("en-US")} ${more === 1 ? "person" : "people"}`}</span>}
    </div>
  );
}
