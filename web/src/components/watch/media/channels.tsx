"use client";

/**
 * Sonara Watch (Phase 37), WM: the YouTube channels you watch for new music videos (monitoring targets of kind
 * `channel`, `collections.use`) and the form to watch another one. Owned by WM.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ExternalLink, Tv } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { formatRelativeTime } from "@/lib/utils/format";
import { watchKeys } from "@/lib/watch/api";
import {
  VIDEO_EXCLUSIONS,
  VIDEO_EXCLUSION_LABELS,
  VIDEO_KINDS,
  VIDEO_KIND_LABELS,
  VIDEO_POLICIES,
  VIDEO_POLICY_INFO,
  channelPageUrl,
  channelPolicy,
  channelsApi,
  kindsSummary,
  looksLikeChannel,
  mediaKeys,
  type ChannelFilters,
  type VideoExclusion,
  type VideoKind,
  type VideoPolicy,
} from "@/lib/watch/media";
import type { TargetView } from "@/lib/watch/types";

function ChannelRow({ target, onRemove, removing }: { target: TargetView; onRemove: () => void; removing: boolean }) {
  const policy = channelPolicy(target);
  const kinds = Array.isArray(target.filters?.kinds) ? (target.filters.kinds as string[]) : [];
  return (
    <li className="grid min-w-0 gap-2 p-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-start" data-testid="watched-channel">
      <div className="grid min-w-0 gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="min-w-0 truncate font-medium">{target.name}</span>
          {target.state === "paused" && <ToneBadge tone="neutral">{target.paused_reason === "cap" ? "Paused: over the server’s limit" : "Paused"}</ToneBadge>}
        </div>
        <p className="flex min-w-0 flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
          <a href={channelPageUrl(target)} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 rounded-sm underline outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
            YouTube channel <ExternalLink className="size-3" aria-hidden />
          </a>
          <span>· {policy ? VIDEO_POLICY_INFO[policy].label : "Your monitoring profile decides"}</span>
          <span>· {kindsSummary(kinds)}</span>
          <span>· {target.last_checked_at ? `checked ${formatRelativeTime(target.last_checked_at)}` : "not checked yet"}</span>
        </p>
        {target.last_error && (
          <p className="flex min-w-0 items-start gap-1.5 text-xs text-destructive">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
            <span className="break-words">Last check failed: {target.last_error}</span>
          </p>
        )}
      </div>
      <Button size="sm" variant="outline" disabled={removing} onClick={onRemove} aria-label={`Stop watching ${target.name}`}>
        Stop watching
      </Button>
    </li>
  );
}

function toggle<T>(list: T[], value: T, on: boolean): T[] {
  return on ? [...list.filter((v) => v !== value), value] : list.filter((v) => v !== value);
}

/** The form to watch a channel: its link, what happens with a new video, which kinds, what's left out. */
export function AddChannelForm({ onAdded }: { onAdded?: () => void }) {
  const user = useCurrentUser();
  const canAcquire = hasPermission(user, "acquisition.request");
  const queryClient = useQueryClient();
  const id = useId();
  const [link, setLink] = useState("");
  const [policy, setPolicy] = useState<VideoPolicy>("notify");
  const [kinds, setKinds] = useState<VideoKind[]>([]);
  const [exclude, setExclude] = useState<VideoExclusion[]>([...VIDEO_EXCLUSIONS]);
  const [error, setError] = useState<string | null>(null);
  const policies = VIDEO_POLICIES.filter((p) => canAcquire || !VIDEO_POLICY_INFO[p].acquires);
  const create = useMutation({
    mutationFn: () => {
      const filters: ChannelFilters = { policy, exclude };
      if (kinds.length) filters.kinds = VIDEO_KINDS.filter((k) => kinds.includes(k));
      return channelsApi.create({ channel_url: link, filters });
    },
    onSuccess: (target) => {
      toast.success(`Watching ${target.name}`);
      setLink("");
      setError(null);
      void queryClient.invalidateQueries({ queryKey: watchKeys.targets });
      onAdded?.();
    },
    onError: (e) => setError(errorMessage(e, "Couldn’t watch this channel.")),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!looksLikeChannel(link)) {
      setError("Paste a YouTube channel link (youtube.com/@name or youtube.com/channel/UC…) or a channel id.");
      return;
    }
    create.mutate();
  };
  return (
    <form onSubmit={submit} className="grid gap-4 rounded-xl border p-4" aria-label="Watch a channel" data-testid="add-channel">
      <FormField label="Channel link" error={error} hint="Sonara reads the channel’s public feed: its latest uploads only, about 15.">
        {(control) => <Input {...control} value={link} onChange={(e) => setLink(e.target.value)} placeholder="https://www.youtube.com/@artist" autoComplete="off" />}
      </FormField>
      <FormField label="When a new video appears" hint={VIDEO_POLICY_INFO[policy].description}>
        {(control) => <SelectField {...control} value={policy} onValueChange={setPolicy} options={policies.map((p) => ({ value: p, label: VIDEO_POLICY_INFO[p].label }))} />}
      </FormField>
      <fieldset className="grid gap-2">
        <legend className="text-sm font-medium">Kinds of video</legend>
        <p className="text-[0.8rem] text-muted-foreground">None chosen: any kind is shown, and only official videos are downloaded.</p>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          {VIDEO_KINDS.map((kind) => (
            <label key={kind} htmlFor={`${id}-kind-${kind}`} className="flex min-h-6 items-center gap-2 text-sm">
              <Checkbox id={`${id}-kind-${kind}`} checked={kinds.includes(kind)} onCheckedChange={(v) => setKinds((list) => toggle(list, kind, v === true))} />
              {VIDEO_KIND_LABELS[kind]}
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset className="grid gap-2">
        <legend className="text-sm font-medium">Leave out</legend>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          {VIDEO_EXCLUSIONS.map((kind) => (
            <label key={kind} htmlFor={`${id}-exclude-${kind}`} className="flex min-h-6 items-center gap-2 text-sm">
              <Checkbox id={`${id}-exclude-${kind}`} checked={exclude.includes(kind)} onCheckedChange={(v) => setExclude((list) => toggle(list, kind, v === true))} />
              {VIDEO_EXCLUSION_LABELS[kind]}
            </label>
          ))}
        </div>
      </fieldset>
      <div>
        <Button type="submit" disabled={create.isPending || !link.trim()}>
          Watch channel
        </Button>
      </div>
    </form>
  );
}

/** The channels you watch, and the form to watch another. Needs `collections.use` (monitoring targets). */
export function WatchedChannels() {
  const queryClient = useQueryClient();
  const [adding, setAdding] = useState(false);
  const list = useQuery({ queryKey: mediaKeys.channels, queryFn: channelsApi.list });
  const remove = useMutation({
    mutationFn: (target: TargetView) => channelsApi.remove(target.id),
    onSuccess: (_r, target) => toast.success(`Stopped watching ${target.name}. Videos it found stay.`),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t stop watching this channel.")),
    onSettled: () => void queryClient.invalidateQueries({ queryKey: watchKeys.targets }),
  });
  if (list.isPending) {
    return (
      <LoadingRegion label="Loading watched channels">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (list.isError) {
    if (isApiError(list.error) && list.error.code === "not_supported") {
      return <EmptyState icon={Tv} title="Watching channels isn’t available on this server yet" description="Channels are watched as monitoring targets, which this server doesn’t offer yet. Videos of artists you monitor still appear below." />;
    }
    return <ErrorState error={list.error} title="Couldn’t load your channels" onRetry={() => void list.refetch()} />;
  }
  const channels = list.data.items.filter((t) => t.kind === "channel" && t.state !== "archived");
  return (
    <div className="grid gap-3">
      {channels.length === 0 ? (
        <p className="text-sm text-muted-foreground">You don’t watch any channels yet.</p>
      ) : (
        <ul className="divide-y rounded-xl border" aria-label="Watched channels">
          {channels.map((t) => (
            <ChannelRow key={t.id} target={t} removing={remove.isPending && remove.variables?.id === t.id} onRemove={() => remove.mutate(t)} />
          ))}
        </ul>
      )}
      {adding ? (
        <AddChannelForm onAdded={() => setAdding(false)} />
      ) : (
        <div>
          <Button variant="outline" onClick={() => setAdding(true)}>
            Watch a channel
          </Button>
        </div>
      )}
    </div>
  );
}
