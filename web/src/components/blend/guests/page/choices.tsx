"use client";

/** Sonara Blend (Phase 42), guests (BQ): the name and the switches a guest decides about, when joining and later. */
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { MAX_NAME, type GuestChoices, type GuestInvitation } from "@/lib/blend/guest-client";
import { formatDateTime } from "@/lib/utils/format";

export interface GuestDetails extends GuestChoices {
  name: string;
}

/** What is sent for what the form shows: someone anonymous sends no name and can't have it beside tracks. */
export function sentDetails(details: GuestDetails): GuestDetails {
  return details.anonymous ? { ...details, name: "", attribution: false } : { ...details, name: details.name.trim() };
}

export function GuestDetailsFields({
  value,
  onChange,
  error,
  asked,
}: {
  value: GuestDetails;
  onChange: (value: GuestDetails) => void;
  error?: string | null;
  asked?: GuestInvitation["asked"];
}) {
  const wish = (on: boolean | undefined) => (on ? " The person who runs this Blend would like this on." : "");
  return (
    <div className="grid gap-2">
      <FormField
        label="Your name"
        error={error}
        hint={value.anonymous ? "Not needed while you stay anonymous." : "How people in this Blend see you, with “(guest)” behind it. It doesn’t have to be your real name."}
      >
        {(props) => (
          <Input
            {...props}
            value={value.anonymous ? "" : value.name}
            maxLength={MAX_NAME}
            disabled={value.anonymous}
            autoComplete="nickname"
            onChange={(e) => onChange({ ...value, name: e.target.value })}
          />
        )}
      </FormField>
      <div className="divide-y">
        <SwitchRow
          title="Stay anonymous"
          description="People see that someone takes part, not who. Your name isn’t kept."
          control={(props) => <Switch {...props} checked={value.anonymous} onCheckedChange={(anonymous) => onChange({ ...value, anonymous })} />}
        />
        <SwitchRow
          title="Show my name beside tracks"
          description={`When a track is there because of you, and when you like it or vote on it. Off: your taste and votes still count, without your name.${wish(asked?.attribution)}`}
          disabled={value.anonymous}
          control={(props) => (
            <Switch {...props} disabled={value.anonymous} checked={value.attribution && !value.anonymous} onCheckedChange={(attribution) => onChange({ ...value, attribution })} />
          )}
        />
        <SwitchRow
          title="Compare my music with other people’s"
          description={`People in the Blend then see a score, and what you have in common.${wish(asked?.compatibility)}`}
          control={(props) => <Switch {...props} checked={value.compatibility} onCheckedChange={(compatibility) => onChange({ ...value, compatibility })} />}
        />
      </div>
    </div>
  );
}

/** What is kept, who sees it and until when. The same words before joining and later. */
export function GuestTerms({ until }: { until: string }) {
  return (
    <ul className="grid list-disc gap-1.5 pl-5 text-sm text-pretty">
      <li>The artists, genres, answers, lists and ratings you enter here are used to make this Blend’s playlist, and for nothing else.</li>
      <li>Nothing else is read: not what you listen to, and no music or files on your device.</li>
      <li>People in this Blend see that you’re in it, and the playlist your taste helped make. The switches on this page decide what else they see.</li>
      <li>
        Everything you enter is deleted on {formatDateTime(until)}, or sooner when you leave. Backups this server made before may keep a copy until they’re replaced.
      </li>
      <li>Whoever runs this server can reach what is stored on it.</li>
    </ul>
  );
}
