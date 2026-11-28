"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { SCOPES } from "@/lib/developer/developer";
import { PageIntro, SettingsSection } from "./settings-section";

/** The developer guide (Sonara-Docs DEVELOPERS.md), in the app. The OpenAPI reference is served at /api/docs. */

function Table({ caption, head, rows }: { caption: string; head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="min-w-0 overflow-x-auto rounded-xl border" role="region" aria-label={caption} tabIndex={0}>
      <table className="w-full min-w-[32rem] text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
          <tr>
            {head.map((h) => (
              <th key={h} scope="col" className="px-3 py-2 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i} className="border-t align-top">
              {row.map((cell, j) =>
                j === 0 ? (
                  <th key={j} scope="row" className="px-3 py-2 text-left font-medium">
                    {cell}
                  </th>
                ) : (
                  <td key={j} className="px-3 py-2">
                    {cell}
                  </td>
                ),
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const C = ({ children }: { children: ReactNode }) => <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs break-all">{children}</code>;

function Pre({ children }: { children: string }) {
  return (
    <pre className="min-w-0 overflow-x-auto rounded-xl border bg-background/60 p-3 font-mono text-xs leading-relaxed" tabIndex={0} aria-label="Example">
      {children}
    </pre>
  );
}

export function DeveloperDocsPage() {
  return (
    <div className="grid min-w-0 gap-6" data-testid="developer-docs">
      <div>
        <Button asChild variant="ghost" size="sm">
          <Link href="/settings/developer">
            <ArrowLeft aria-hidden /> Developer
          </Link>
        </Button>
      </div>
      <PageIntro
        title="Building on Sonara"
        description="A documented REST API, a real-time event stream and embeddable Now Playing widgets."
        actions={
          <Button asChild variant="outline" size="sm">
            <a href="/api/docs" target="_blank" rel="noreferrer">
              Open the API reference
            </a>
          </Button>
        }
      />
      <SettingsSection title="Authentication">
        <Table
          caption="Ways to authenticate"
          head={["Method", "Use it for", "How"]}
          rows={[
            ["Session cookie", "The web app", <>Sign in; writes need the <C>X-CSRF-Token</C> header</>],
            ["Session token", "Apps that sign in as a user", <><C>POST /api/v1/auth/login</C> with <C>{'"issue_token": true'}</C>, then <C>Authorization: Bearer &lt;token&gt;</C></>],
            ["API key", "Scripts, bots, home automation, overlays", <>Settings → Developer → API keys, then <C>Authorization: Bearer snr_…</C></>],
            ["Widget token", "Public widgets on websites and streams", "Settings → Developer → Widgets; the token is part of the widget URL"],
          ]}
        />
        <p className="text-sm text-muted-foreground text-pretty">
          API keys act as you, limited to their scopes. They’re shown once and stored only as a hash; give them an expiry date and revoke them at any time. A request outside a key’s
          scopes gets <C>403</C> with <C>error.details.missing_scope</C>; your account’s own permissions still apply.
        </p>
        <Table caption="API key scopes" head={["Scope", "Allows"]} rows={SCOPES.map((s) => [<C key={s.value}>{s.value}</C>, s.description])} />
      </SettingsSection>
      <SettingsSection title="Now Playing">
        <p className="text-sm text-pretty">
          <C>GET /api/v1/me/now-playing</C> returns what you’re playing. Positions aren’t pushed every second: take <C>position_ms</C> and, while <C>status</C> is{" "}
          <C>playing</C>, add the time since <C>updated_at</C>.
        </p>
        <p className="text-sm text-muted-foreground text-pretty">
          Public sharing is off by default. In Settings → Privacy, choose a handle and switch on Now Playing, history or statistics. Then, without signing in:{" "}
          <C>/api/v1/public/users/&lt;handle&gt;/now-playing</C>, <C>…/recently-played</C>, <C>…/statistics</C> and <C>…/now-playing.svg</C>. Public responses never include devices,
          file paths, usernames or server details.
        </p>
      </SettingsSection>
      <SettingsSection title="Real-time events">
        <ol className="grid list-decimal gap-2 pl-5 text-sm text-pretty">
          <li>
            Connect to <C>wss://&lt;server&gt;/api/v1/ws</C> with a session cookie, a bearer token, an API key (<C>playback:read</C>) or <C>?widget=wgt_…</C> for public Now Playing.
          </li>
          <li>
            The server sends <C>hello</C> (version, seq, heartbeat, reconnect window, channels), then <C>snapshot</C> with <C>now_playing</C>.
          </li>
          <li>
            Send <C>{'{"type": "subscribe", "channels": ["playback"], "since": <seq>}'}</C>. Missed events are replayed in order; if too many were missed you get <C>resync</C>.
          </li>
          <li>
            Events look like <C>{"{ id, type, version, ts, seq, session_id, payload }"}</C>. The server pings every 25 seconds when idle; reconnect with a growing delay and pass the last <C>seq</C>.
          </li>
        </ol>
        <Table
          caption="Event channels"
          head={["Channel", "Events", "Needs"]}
          rows={[
            [<C key="p">playback</C>, "playback.started, .paused, .resumed, .stopped, .seeked, .track_changed, .completed, .queue_updated, .device_changed", "library.stream (keys: playback:read)"],
            [<C key="l">library</C>, "library.track_added, library.track_removed", "library.view (keys: library:read)"],
            [<C key="pl">playlist</C>, "playlist.updated (playlists you own or collaborate on)", "library.view (keys: playlists:read)"],
            [<C key="d">download</C>, "download.progress, .completed, .failed", "acquisition.request (keys: downloads:read)"],
          ]}
        />
        <p className="text-sm text-muted-foreground text-pretty">
          Limits: 10 connections per user per server process; more than 60 messages in 10 seconds closes the socket (1008). Close codes: 4401 not signed in, 4403 not allowed, 4429 too many
          connections. Server-sent events are a listen-only alternative: <C>GET /api/v1/events?channels=playback,library&amp;since=&lt;seq&gt;</C>.
        </p>
        <Pre>{`const ws = new WebSocket("wss://music.example.com/api/v1/ws?widget=wgt_yourWidgetToken");
ws.onmessage = (message) => {
  const data = JSON.parse(message.data);
  if (data.type === "snapshot") console.log(data.now_playing?.track?.title);
};`}</Pre>
      </SettingsSection>
      <SettingsSection title="Widgets">
        <Table
          caption="Widget formats"
          head={["Format", "URL (/api/v1/public/widgets/<token>…)", "Notes"]}
          rows={[
            ["HTML (iframe, OBS)", <C key="h">.html</C>, "Refreshes itself; transparent backgrounds work in OBS"],
            ["JavaScript", <C key="j">.js</C>, "Inserts the iframe where the script tag is"],
            ["SVG", <C key="s">.svg</C>, "For Markdown and READMEs; the cover is embedded"],
            ["PNG", <C key="p">.png</C>, "For places that don’t show SVG"],
            ["JSON", <C key="o">.json</C>, "{ now_playing, last_played, options }"],
            ["Events", <C key="e">/events</C>, "Server-sent events with fresh JSON on playback changes"],
          ]}
        />
        <p className="text-sm text-muted-foreground text-pretty">
          Widgets show only what your public profile shares. With allowed domains set, the HTML widget can only be framed by those sites and the JSON and event endpoints answer only their
          origins; images can’t be limited. Revoking a widget breaks every embed that uses it.
        </p>
      </SettingsSection>
      <SettingsSection title="Rate limits">
        <p className="text-sm text-pretty">
          Public endpoints: 240 requests per minute per address and endpoint group. Over a limit you get <C>429</C> with a <C>Retry-After</C> header. Cache Now Playing for a few seconds and
          use the event stream instead of polling quickly.
        </p>
      </SettingsSection>
    </div>
  );
}
