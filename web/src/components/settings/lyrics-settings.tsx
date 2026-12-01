"use client";

import { ArrowDown, ArrowUp, KeyRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import type { LyricsProvider } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { PROVIDER_LABELS, fullOrder, lyricsSettingsProblems, moveProvider } from "@/lib/lyrics/providers";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

/** The order lyrics sources are ranked in, moved with up and down buttons (keyboard and screen reader friendly). */
function ProviderOrder({ order, onChange }: { order: LyricsProvider[]; onChange: (order: LyricsProvider[]) => void }) {
  return (
    <div className="grid gap-2 py-3" data-testid="lyrics-provider-order">
      <span className="text-sm font-medium" id="lyrics-order-title">
        Which lyrics win
      </span>
      <p className="text-[0.8rem] text-muted-foreground" id="lyrics-order-help">
        Synced lyrics always beat plain text. Among synced lyrics, the source higher in this list wins (word-by-word timings beat line timings within a source). A hand edit or lyrics someone chose always stay.
      </p>
      <ol className="grid gap-1.5" aria-labelledby="lyrics-order-title" aria-describedby="lyrics-order-help">
        {order.map((provider, index) => (
          <li key={provider} className="flex min-w-0 items-center gap-2 rounded-lg border px-3 py-2" data-provider={provider}>
            <span className="w-5 shrink-0 text-sm tabular-nums text-muted-foreground">{index + 1}.</span>
            <span className="grid min-w-0 flex-1 gap-0.5">
              <span className="text-sm font-medium">{PROVIDER_LABELS[provider].label}</span>
              <span className="text-[0.8rem] text-muted-foreground">{PROVIDER_LABELS[provider].description}</span>
            </span>
            <Button
              type="button"
              size="icon-sm"
              variant="ghost"
              disabled={index === 0}
              aria-label={`Move ${PROVIDER_LABELS[provider].label} up`}
              onClick={() => onChange(moveProvider(order, index, -1))}
            >
              <ArrowUp aria-hidden />
            </Button>
            <Button
              type="button"
              size="icon-sm"
              variant="ghost"
              disabled={index === order.length - 1}
              aria-label={`Move ${PROVIDER_LABELS[provider].label} down`}
              onClick={() => onChange(moveProvider(order, index, 1))}
            >
              <ArrowDown aria-hidden />
            </Button>
          </li>
        ))}
      </ol>
    </div>
  );
}

function LyricsForm() {
  const settings = useSettingsGroup("lyrics", lyricsSettingsProblems);
  const v = settings.value;
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save();
      }}
    >
      <SettingsSection
        title="Sources"
        description="Lyrics from your files’ tags and .lrc files next to them are always used. LRCLIB is a free online lyrics database; only the title, artist, album and length are sent. lrc.red is off unless you turn it on."
        footer={
          v && (
            <>
              {settings.dirty && (
                <Button type="button" variant="ghost" onClick={settings.reset}>
                  Discard changes
                </Button>
              )}
              <Button type="submit" disabled={!settings.dirty || settings.saving}>
                {settings.saving ? "Saving…" : "Save changes"}
              </Button>
            </>
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-40" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load lyrics settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          v && (
            <div className="grid">
              <SwitchRow
                className="pt-0"
                title="Look lyrics up on LRCLIB"
                description="When a track has no synced lyrics, ask lrclib.net (free, no account). Turn off to keep Sonara from contacting it."
                control={(p) => <Switch {...p} checked={v.lrclib_enabled} onCheckedChange={(lrclib_enabled) => settings.setDraft((c) => ({ ...c, lrclib_enabled }))} />}
              />
              <SwitchRow
                title="Look up in the background"
                description="Work through the library every 15 minutes instead of only when someone opens a track’s lyrics."
                disabled={!v.lrclib_enabled && !v.lrcred_enabled}
                control={(p) => (
                  <Switch {...p} checked={v.prefetch} disabled={!v.lrclib_enabled && !v.lrcred_enabled} onCheckedChange={(prefetch) => settings.setDraft((c) => ({ ...c, prefetch }))} />
                )}
              />
              <SwitchRow
                title="Save .lrc files next to the audio"
                description="Also write fetched synced lyrics as an .lrc file beside the track, in managed library folders only. Existing files are never overwritten."
                control={(p) => <Switch {...p} checked={v.write_sidecar} onCheckedChange={(write_sidecar) => settings.setDraft((c) => ({ ...c, write_sidecar }))} />}
              />
              <SwitchRow
                title="Let people share lyrics with LRCLIB"
                description="People allowed to share lyrics (a role permission) can publish lyrics they synced or that came with their files to lrclib.net, and report wrong ones. LRCLIB is public and keeps everything published: it can’t be taken back. Only the song’s title, artist, album and length go with the lyrics, never who shared them."
                disabled={!v.lrclib_enabled}
                control={(p) => (
                  <Switch {...p} checked={v.sharing} disabled={!v.lrclib_enabled} onCheckedChange={(sharing) => settings.setDraft((c) => ({ ...c, sharing }))} />
                )}
              />
              <SwitchRow
                title="Look lyrics up on lrc.red"
                description={
                  <>
                    Also ask{" "}
                    <a href="https://lrc.red/api" target="_blank" rel="noreferrer noopener" className="underline underline-offset-2">
                      lrc.red
                    </a>
                    , a free synced-lyrics catalog. Its terms ask every app for a contact email address, sent with each request, and for lrc.red to be credited wherever its lyrics are shown (Sonara links to it). Only the title and artist are sent. Its lyrics are never written to .lrc files or shared to LRCLIB.
                  </>
                }
                control={(p) => (
                  <Switch {...p} checked={Boolean(v.lrcred_enabled)} onCheckedChange={(lrcred_enabled) => settings.setDraft((c) => ({ ...c, lrcred_enabled }))} data-testid="lyrics-lrcred-enabled" />
                )}
              />
              <FormField
                className="pb-3"
                label="Contact email for lrc.red"
                optional={!v.lrcred_enabled}
                error={settings.errors.lrcred_contact}
                hint="Sent to lrc.red in every request so they can reach whoever runs this server."
              >
                {(control) => (
                  <Input
                    {...control}
                    type="email"
                    autoComplete="email"
                    value={v.lrcred_contact ?? ""}
                    onChange={(e) => settings.setDraft((c) => ({ ...c, lrcred_contact: e.target.value || null }))}
                    data-testid="lyrics-lrcred-contact"
                  />
                )}
              </FormField>
              <ProviderOrder order={fullOrder(v.provider_order)} onChange={(provider_order) => settings.setDraft((c) => ({ ...c, provider_order }))} />
              <div className="grid gap-2 pt-3">
                <span className="text-sm font-medium" id="lyrics-retimed-title">
                  A speed edit’s original lyrics
                </span>
                <p className="text-[0.8rem] text-muted-foreground" id="lyrics-retimed-help">
                  Nightcore, sped up and slowed edits rarely have lyrics of their own. Their original’s synced lyrics can be retimed to them: from the original in your library when it’s linked, else from LRCLIB. Covers and other new performances never borrow another recording’s timing.
                </p>
                <RadioGroup
                  value={v.retimed_lyrics ?? "apply"}
                  onValueChange={(value) => settings.setDraft((c) => ({ ...c, retimed_lyrics: value as "apply" | "suggest" }))}
                  className="grid gap-2 sm:grid-cols-2"
                  aria-labelledby="lyrics-retimed-title"
                  aria-describedby="lyrics-retimed-help"
                  data-testid="lyrics-retimed-mode"
                >
                  {(
                    [
                      ["apply", "Use them automatically", "When an edit has no synced lyrics of its own, keep the retimed ones."],
                      ["suggest", "Only suggest them", "Offer them in the lyrics chooser, with how they were retimed; nothing is kept automatically."],
                    ] as const
                  ).map(([value, title, desc]) => (
                    <Label
                      key={value}
                      htmlFor={`lyrics-retimed-${value}`}
                      className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5"
                    >
                      <RadioGroupItem id={`lyrics-retimed-${value}`} value={value} className="mt-0.5" />
                      <span className="grid gap-0.5">
                        <span className="text-sm font-medium">{title}</span>
                        <span className="text-[0.8rem] font-normal text-muted-foreground">{desc}</span>
                      </span>
                    </Label>
                  ))}
                </RadioGroup>
              </div>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

export function LyricsSettingsPage() {
  const user = useCurrentUser();
  if (!hasPermission(user, "metadata.edit") && !hasPermission(user, "system.manage")) {
    return <EmptyState icon={KeyRound} title="You don’t have access to this page" description="Lyrics settings are for people who edit metadata or manage the server." />;
  }
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Lyrics" description="Lyrics are stored in Sonara, so they keep working offline. Editors can add, edit and time them from the lyrics panel." />
      <LyricsForm />
    </div>
  );
}
