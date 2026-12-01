# Sonara cloud gateway

An optional Cloudflare Worker that streams music from a private Cloudflare R2 bucket to Sonara's players, and holds
transfer limits strictly. It's the "managed cloud gateway" delivery mode of Sonara Storage (Phase 34). Nothing here
runs unless you deploy it and choose it for a storage location.

Sonara has three ways to stream a file on cloud storage:

| Mode | Who sends the bytes | Limits |
|---|---|---|
| Through Sonara (proxied) | your Sonara server | strict, but every byte passes through your server |
| Directly from the provider | the bucket, through a short-lived signed link | estimated: a signed link works for anyone who has it until it expires, and Sonara can't count what's downloaded |
| Through the cloud gateway | this Worker, reading the bucket through a binding | strict, without the traffic going through your server |

## How it works

1. A player asks Sonara for a track. Sonara checks the listener's permissions (and allowances, when they're set up),
   then answers `307` to `https://<gateway>/m/<playback token>`.
2. The token is signed by Sonara with a secret it shares with the Worker (HMAC-SHA256). It names one object, the
   storage location, the user, the device, a stream id, an expiry and a **byte budget**.
3. The Worker checks the token (signature compared in constant time, expiry with 30 seconds of clock tolerance),
   then asks the user's Durable Object to **reserve** the requested range within the budget, atomically.
4. It reads exactly that range from R2 through the `MEDIA` binding and streams it (`206` with `Content-Range`),
   counting what the client actually pulls. When the response ends or the client goes away, the reservation is
   **settled**: bytes sent become counted, bytes never sent are released.
5. Every 30 seconds (and once more when a token expires) the Durable Object reports usage to Sonara in a signed,
   retried batch. Sonara records it as exact transfer and settles the allowance it reserved for the token.
6. When a token's budget runs out, the Worker asks Sonara to top it up. Sonara reserves more of the user's allowance
   first, or says no.

## What it enforces

- **Only Sonara-issued links**: an unsigned, tampered, expired or foreign token gets `403` before storage is touched.
  Tokens for another storage location (`SONARA_LOCATION_ID`) or outside `KEY_PREFIX` are refused.
- **Byte budgets**: a token never serves more new bytes than its budget. A request past it gets `403
  budget_exhausted`; an open-ended range (`bytes=N-`) is cut at the budget, and players continue with the next range.
- **Range accounting**: each byte counts once per token. Overlapping and repeated ranges, seeking back and retries
  after a dropped connection cost nothing more; a cancelled response counts only what it sent. Repeats aren't free
  forever: everything sent for a token, repeats included, stays under `REPEAT_FACTOR` (2) × its budget, and a token
  allows at most `MAX_REQUESTS_PER_TOKEN` requests.
- **Concurrent requests**: reservations go through one Durable Object per user, one at a time, so parallel requests
  can't together exceed a budget or a stream limit.
- **Simultaneous streams**: devices of one account streaming at once, from Sonara's limit in the token or
  `MAX_STREAMS_PER_USER`, whichever is lower. A device's next track or crossfade counts as the same stream. Past the
  limit: `429 too_many_streams` with `Retry-After`.
- **Exact usage**: what was sent, per user, device, token and purpose, reported to Sonara.
- **A private bucket**: the Worker reads R2 through a binding and needs no public access. It refuses to serve at all
  (`500 misconfigured`) when the binding, the Durable Object or the secret is missing.

## What it doesn't do

- **A token is a bearer credential** until it expires, within its budget: whoever has the link can use what's left of
  it. Sonara can refuse it more budget (a disabled account, an exhausted allowance), and a new secret stops every
  token at once (after the previous one is retired), but a token can't be revoked on its own before it expires.
- **It can't see whether your bucket is public.** If the bucket has its public `r2.dev` address turned on, or a custom
  domain connected to the bucket itself, people who know an object's key can fetch it around the gateway. Keep both
  off (they are by default). Sonara refuses gateway streaming for a location it reads without credentials.
- **CORS isn't access control.** `ALLOWED_ORIGINS` only decides which sites' scripts may read responses (the web
  player needs it for its equalizer and visuals); the token is what authorizes.
- **It isn't a spending cap.** Cloudflare bills you directly, and Sonara's cost figures are estimates from its own
  counts.
- It doesn't transcode, cache across users or serve other S3 providers (it reads R2 through a binding).

## Set it up

You need a Cloudflare account with R2, the bucket your Sonara storage location uses, Node.js 20+ and
[wrangler](https://developers.cloudflare.com/workers/wrangler/).

1. **Make a secret** of at least 32 characters, for example `openssl rand -base64 48`.
2. **In Sonara**: Settings → Storage → the location → Streaming → Cloud gateway. Enter the Worker's address (the
   `workers.dev` address wrangler will print, or your own domain) and the secret, and save. The page shows the
   Worker settings for this location.
3. **Configure the Worker**: copy `wrangler.toml.example` to `wrangler.toml` (git ignores it) and fill in the bucket
   name, `SONARA_URL` (Sonara's public https address), `SONARA_LOCATION_ID`, `KEY_PREFIX` (the location's prefix)
   and `ALLOWED_ORIGINS`.
4. **Deploy**:
   ```bash
   cd deploy/cloud-gateway
   npx wrangler login
   npx wrangler secret put GATEWAY_SECRET     # paste the secret from step 1
   npx wrangler deploy
   ```
5. **Check it**: `https://<gateway>/health` answers `{"ok": true}` when the binding, the Durable Object and the
   secret are in place (it lists what's missing otherwise, never values). Then use **Check the gateway** on the
   location's Streaming tab: the browser loads a tiny silent test file through the gateway, the way the player does.
6. **Switch**: choose "Through the cloud gateway" as the location's streaming mode and save.

Sonara must be reachable from Cloudflare at `SONARA_URL` for usage reports and top-ups
(`POST /api/v1/storage/gateway/<location id>/usage|reserve`). If it isn't, playback within each token's budget keeps
working, top-ups are refused, and reports wait in the Durable Object (retried for up to 7 days).

### Rotating the secret

1. Make a new secret. On the Worker: `npx wrangler secret put GATEWAY_SECRET` with the new one and
   `npx wrangler secret put GATEWAY_SECRET_PREVIOUS` with the old one. The Worker now accepts tokens signed with
   either and signs its reports with both.
2. In Sonara, enter the new secret on the Streaming tab and save. Sonara signs new tokens with it and still accepts
   reports signed with the old one.
3. Once the last tokens signed with the old secret have expired (the location's link lifetime), run
   `npx wrangler secret delete GATEWAY_SECRET_PREVIOUS` and choose **Stop accepting the previous secret** in Sonara.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `MEDIA` (R2 binding) | required | the location's bucket |
| `LIMITER` (Durable Object binding) | required | class `GatewayLimiter` |
| `GATEWAY_SECRET` (secret) | required | the secret entered in Sonara, at least 32 characters |
| `GATEWAY_SECRET_PREVIOUS` (secret) | none | the previous secret, during a rotation only |
| `SONARA_URL` | required | Sonara's public https address |
| `SONARA_LOCATION_ID` | required | the storage location's id |
| `KEY_PREFIX` | empty | the location's prefix; keys outside it are refused |
| `ALLOWED_ORIGINS` | `*` | origins allowed to read responses from scripts, comma-separated |
| `CLOCK_SKEW_SECONDS` | 30 | clock difference allowed on token expiry |
| `MAX_STREAMS_PER_USER` | 0 | devices streaming at once per user (0: only Sonara's limit) |
| `STREAM_IDLE_SECONDS` | 30 | a device stops counting as streaming this long after its last request |
| `REPEAT_FACTOR` | 2 | bytes sent per token, repeats included, stay under this × its budget |
| `MAX_REQUESTS_PER_TOKEN` | 2000 | requests one token may make |
| `FLUSH_INTERVAL_SECONDS` | 30 | how often usage is reported |
| `LEASE_TTL_SECONDS` | 900 | a response not settled by then counts as fully sent |
| `MIN_RESPONSE_BYTES` | 262144 | an open-ended range is cut at the budget only if at least this much is left |
| `TOPUP_TIMEOUT_MS` | 5000 | how long to wait for Sonara when topping up |

## Costs

Cloudflare bills the gateway to your account. What it uses per request, so you can estimate with Cloudflare's
current prices (see Cloudflare's pricing pages for [Workers](https://developers.cloudflare.com/workers/platform/pricing/),
[Durable Objects](https://developers.cloudflare.com/durable-objects/platform/pricing/) and
[R2](https://developers.cloudflare.com/r2/pricing/); prices and free allowances change, so check them there):

- each media request (`GET`/`HEAD`): one Worker request, two Durable Object requests (reserve and settle; one for
  `HEAD`) and one R2 Class B operation, plus one more Class B operation when Sonara didn't know the file's size or
  the client sent `If-Range`;
- usage reports: about one Worker subrequest per active user every 30 seconds;
- Durable Object duration while a user's requests are being handled, and its storage (a few kilobytes per user);
- R2 egress to the Worker is free; R2 storage is billed as before.

Players read in ranges (a few requests per track, more when seeking), so request counts drive the cost. To see
gateway charges in Sonara's estimates, add them to the provider's prices in Sonara; the figures stay estimates and
never match Cloudflare's bill exactly.

## Develop and test

The tests run on Node with in-memory fakes of R2, Durable Objects and Sonara's callbacks: no network, no
Cloudflare account, no dependencies.

```bash
cd deploy/cloud-gateway
npm test
```

`test/vectors.json` is shared with Sonara's tests (`server/tests/unit/test_storage_gateway_unit.py`): a token and a
callback signature both sides must produce and accept byte for byte. The token format, callbacks and settling are
documented in Sonara's `docs/API.md` ("Cloud gateway").
